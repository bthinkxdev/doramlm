"""
Copy the original SQLite store into a freshly migrated PostgreSQL database.

The source file is opened read-only. Everything happens in one transaction: it either matches
completely or nothing is written.
"""

from __future__ import annotations

import importlib
import sqlite3
from decimal import Decimal
from pathlib import Path

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

# Rebuilt by Django, or deliberately not carried over (people simply sign in again).
SKIP = {"django_migrations", "django_content_type", "auth_permission", "django_session"}
# Payment secrets are no longer stored in the database; move them to the environment.
SECRET_COLUMNS = {("core_sitesettings", "razorpay_key_id"), ("core_sitesettings", "razorpay_key_secret")}


class Command(BaseCommand):
    help = "Import data from the legacy SQLite database into an empty, migrated PostgreSQL database."

    def add_arguments(self, parser):
        parser.add_argument("source", help="Path to a COPY of the legacy db.sqlite3")
        parser.add_argument("--dry-run", action="store_true", help="Verify everything, then roll back.")

    def handle(self, *args, source: str, dry_run: bool, **options):
        path = Path(source).resolve()
        if not path.is_file():
            raise CommandError(f"No such file: {path}")
        legacy = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            with transaction.atomic():
                self._import(legacy)
                if dry_run:
                    transaction.set_rollback(True)
                    self.stdout.write("Dry run: nothing was kept.")
        finally:
            legacy.close()
        self.stdout.write(self.style.SUCCESS("Import verified."))

    # -----------------------------------------------------------------------------------------
    def _columns(self, cursor, table: str) -> dict[str, tuple]:
        cursor.execute(
            "SELECT column_name, data_type, is_nullable, numeric_scale FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = %s",
            [table],
        )
        return {name: (kind, nullable == "YES", scale) for name, kind, nullable, scale in cursor.fetchall()}

    def _import(self, legacy: sqlite3.Connection) -> None:
        source_tables = {
            row[0]
            for row in legacy.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        models = {m._meta.db_table: m for m in apps.get_models(include_auto_created=True)}
        with connection.cursor() as cursor:
            cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
            target_tables = {row[0] for row in cursor.fetchall()}
            cursor.execute("SELECT EXISTS(SELECT 1 FROM auth_user) OR EXISTS(SELECT 1 FROM orders_order)")
            if cursor.fetchone()[0]:
                raise CommandError("The target database already has users or orders. Import into an empty database.")
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")

            tables = sorted((source_tables & target_tables) - SKIP)
            dropped = []
            for name in sorted(source_tables - target_tables):
                count = legacy.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                if count:
                    dropped.append(f"table {name} ({count} rows, no longer part of the application)")
            content_types = self._content_type_map(legacy, cursor)

            for table in tables:  # clear rows seeded by migrations so identifiers match the source
                if legacy.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
                    cursor.execute(f'DELETE FROM "{table}"')

            report = []
            for table in tables:
                count = self._copy(legacy, cursor, table, models.get(table), content_types, dropped)
                if count:
                    report.append((table, count))

            for table, expected in report:
                cursor.execute(f'SELECT COUNT(*) FROM "{table}"')
                actual = cursor.fetchone()[0]
                if actual != expected:
                    raise CommandError(f"{table}: source {expected} rows, target {actual}")
                self.stdout.write(f"  {expected:6d}  {table}")
            self._reset_sequences(cursor, [t for t, _ in report])
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")  # any broken reference fails here

            self._verify_totals(legacy, cursor)
            self._post_import(cursor)

        for item in dropped:
            self.stdout.write(self.style.WARNING(f"Not carried over: {item}"))

    def _content_type_map(self, legacy, cursor) -> dict[int, int]:
        cursor.execute("SELECT app_label, model, id FROM django_content_type")
        target = {(a, m): i for a, m, i in cursor.fetchall()}
        return {
            old: target.get((a, m))
            for old, a, m in legacy.execute("SELECT id, app_label, model FROM django_content_type")
        }

    def _copy(self, legacy, cursor, table, model, content_types, dropped) -> int:
        info = self._columns(cursor, table)
        rows = legacy.execute(f'SELECT * FROM "{table}"')
        source_columns = [d[0] for d in rows.description]
        data = rows.fetchall()
        if not data:
            return 0
        if table in ("auth_group_permissions", "auth_user_user_permissions"):
            dropped.append(f"{table} ({len(data)} rows: reassign permissions through roles)")
            return 0
        shared = [c for c in source_columns if c in info]
        for column in set(source_columns) - set(info):
            position = source_columns.index(column)
            if any(row[position] not in (None, "") for row in data):
                dropped.append(f"column {table}.{column} (no longer exists)")
        missing = {}
        if model:
            for field in model._meta.concrete_fields:
                if field.column in info and field.column not in source_columns:
                    if field.has_default():
                        missing[field.column] = field.get_default()
                    elif field.null:
                        missing[field.column] = None
                    elif field.empty_strings_allowed:
                        missing[field.column] = ""
        columns = shared + list(missing)
        values = []
        for row in data:
            record = dict(zip(source_columns, row))
            converted = []
            for column in shared:
                value = self._convert(record[column], info[column])
                if (table, column) in SECRET_COLUMNS and value:
                    value = ""
                    dropped.append(f"secret {table}.{column} (set it in the environment and rotate it)")
                if column == "content_type_id" and value is not None:
                    value = content_types.get(value)
                converted.append(value)
            converted += [self._convert(v, info[c]) for c, v in missing.items()]
            values.append(converted)
        quoted = ", ".join(f'"{c}"' for c in columns)
        placeholders = ", ".join(["%s"] * len(columns))
        cursor.executemany(f'INSERT INTO "{table}" ({quoted}) VALUES ({placeholders})', values)
        return len(values)

    @staticmethod
    def _convert(value, column):
        kind, nullable, scale = column
        if value is None:
            return None
        if kind == "boolean":
            return bool(value)
        if kind == "numeric":
            return Decimal(str(value)).quantize(Decimal(1).scaleb(-(scale or 0)))
        if kind == "timestamp with time zone" and isinstance(value, str) and "+" not in value:
            return value + "+00:00"  # Django stored UTC in SQLite
        if kind in ("jsonb", "json") and isinstance(value, (dict, list)):
            import json

            return json.dumps(value)
        return value

    def _reset_sequences(self, cursor, tables) -> None:
        for table in tables:
            if "id" not in self._columns(cursor, table):
                continue
            cursor.execute("SELECT pg_get_serial_sequence(%s, 'id')", [table])
            sequence = cursor.fetchone()[0]
            if sequence:
                cursor.execute(f'SELECT setval(%s, GREATEST((SELECT MAX(id) FROM "{table}"), 1))', [sequence])

    def _verify_totals(self, legacy, cursor) -> None:
        checks = [
            ("order totals", "orders_order", "total_amount"),
            ("order line values", "orders_orderlineitem", "unit_price * quantity"),
            ("payment amounts", "payments_paymenttransaction", "amount"),
            ("product stock", "catalog_product", "stock_quantity"),
            ("variant stock", "catalog_productvariant", "stock_quantity"),
            ("product prices", "catalog_product", "base_price"),
        ]
        for label, table, expression in checks:
            old = legacy.execute(f'SELECT COALESCE(SUM({expression}), 0) FROM "{table}"').fetchone()[0]
            cursor.execute(f'SELECT COALESCE(SUM({expression}), 0) FROM "{table}"')
            new = cursor.fetchone()[0]
            old = Decimal(str(old)).quantize(Decimal("0.01"))
            new = Decimal(str(new)).quantize(Decimal("0.01"))
            if old != new:
                raise CommandError(f"Total mismatch for {label}: source {old}, target {new}")
            self.stdout.write(f"  total {label}: {new} (matches)")

    def _post_import(self, cursor) -> None:
        orders = importlib.import_module("orders.migrations.0018_order_sequence_and_payment_state")
        cursor.execute(orders.SYNC_SEQUENCE)
        orders.backfill(apps, None)
        importlib.import_module("core.migrations.0027_rebrand").rebrand(apps, None)
