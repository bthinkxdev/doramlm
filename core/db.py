"""Database features that application code alone cannot provide.

PostgreSQL is the supported database. SQLite is only a temporary stand-in for local work: it gets
the number sequences but none of the protective triggers.
"""

from __future__ import annotations

from collections.abc import Callable

from django.db import connection, migrations

_CREATE_FUNCTION = """
CREATE OR REPLACE FUNCTION platform_forbid_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Table %% is append-only: %% is not permitted', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;
"""


class PostgresSQL(migrations.RunSQL):
    """``RunSQL`` that does nothing on other databases."""

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            super().database_forwards(app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if schema_editor.connection.vendor == "postgresql":
            super().database_backwards(app_label, schema_editor, from_state, to_state)


def append_only(*tables: str) -> list[PostgresSQL]:
    """Reject UPDATE and DELETE on the given tables at the database level."""
    operations = [PostgresSQL(_CREATE_FUNCTION.replace("%%", "%"), migrations.RunSQL.noop)]
    for table in tables:
        operations.append(
            PostgresSQL(
                f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
                "FOR EACH ROW EXECUTE FUNCTION platform_forbid_change();",
                f"DROP TRIGGER IF EXISTS {table}_append_only ON {table};",
            )
        )
    return operations


def next_sequence_value(name: str, *, sqlite_start: Callable[[], int] = lambda: 1) -> int:
    """
    The next number from the database sequence ``name``.

    SQLite has no sequences, so the stand-in keeps a counter table; ``sqlite_start`` supplies
    the first value and is called only when the counter does not exist yet.
    """
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute("SELECT nextval(%s)", [name])
            return cursor.fetchone()[0]
        cursor.execute("CREATE TABLE IF NOT EXISTS platform_sequence (name text PRIMARY KEY, value integer NOT NULL)")
        cursor.execute("UPDATE platform_sequence SET value = value + 1 WHERE name = %s RETURNING value", [name])
        row = cursor.fetchone()
        if row is None:
            cursor.execute(
                "INSERT INTO platform_sequence (name, value) VALUES (%s, %s) RETURNING value", [name, sqlite_start()]
            )
            row = cursor.fetchone()
        return row[0]
