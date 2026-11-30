#!/usr/bin/env bash
# Prove a backup can be restored: load it into a NEW database and check it.
# Existing databases are never dropped or overwritten.
#
#   DATABASE_URL   required; server and credentials (its database is left untouched)
#   $1             backup folder made by backup.sh
#   $2             name for the new database (must not exist)
#   $3             optional new folder to unpack uploaded files into
#
# When MANAGE is set (for example MANAGE="/srv/dora/venv/bin/python manage.py"), the restored
# copy is also checked for pending migrations and reconciled.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$here/lib.sh"

backup="${1:?Usage: restore_check.sh BACKUP_FOLDER NEW_DATABASE [NEW_FILES_FOLDER]}"
target="${2:?Name the new database to create}"
files="${3:-}"
[[ "$target" =~ ^[a-z][a-z0-9_]{2,62}$ ]] || { echo "Use lower-case letters, digits and underscores." >&2; exit 1; }
[ -f "$backup/database.dump" ] || { echo "No database.dump in $backup" >&2; exit 1; }

(cd "$backup" && sha256sum --check --quiet SHA256SUMS)
load_database_env
source_database="$PGDATABASE"
[ "$target" != "$source_database" ] || { echo "The target must not be the live database." >&2; exit 1; }

createdb --maintenance-db="$source_database" "$target"     # fails if it already exists
pg_restore --no-owner --exit-on-error --dbname="$target" "$backup/database.dump"

psql --dbname="$target" -v ON_ERROR_STOP=1 -At <<'SQL'
SELECT 'migrations=' || count(*) FROM django_migrations;
SELECT 'users=' || count(*) FROM auth_user;
SELECT 'orders=' || count(*) || ' total=' || coalesce(sum(total_amount), 0) FROM orders_order;
SELECT 'payments=' || count(*) || ' total=' || coalesce(sum(amount), 0) FROM payments_paymenttransaction;
SELECT 'members=' || count(*) FROM members_member;
SELECT 'journal_lines=' || count(*) FROM ledger_journalline;
SQL

if [ -n "$files" ]; then
    [ ! -e "$files" ] || { echo "$files already exists; choose a new folder." >&2; exit 1; }
    for name in media private_media; do
        [ -f "$backup/$name.tar.gz" ] || continue
        mkdir -p "$files/$name"
        tar -xzf "$backup/$name.tar.gz" -C "$files/$name"
    done
fi

if [ -n "${MANAGE:-}" ]; then
    restored="$("$PYTHON" -c '
import os, sys
from urllib.parse import urlsplit, urlunsplit
parts = urlsplit(os.environ["DATABASE_URL"])
print(urlunsplit(parts._replace(path="/" + sys.argv[1])))
' "$target")"
    DATABASE_URL="$restored" $MANAGE migrate --check
    DATABASE_URL="$restored" $MANAGE reconcile
fi

echo "Restore into database '$target' verified. Drop it yourself when you have finished inspecting it."
