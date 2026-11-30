# Shared by the backup scripts. Splits DATABASE_URL into libpq variables so the password
# never appears on a command line (and so never in the process list).

PYTHON="${PYTHON:-python3}"

load_database_env() {
    : "${DATABASE_URL:?Set DATABASE_URL}"
    local assignments
    assignments="$("$PYTHON" -c '
import os, shlex, sys
from urllib.parse import unquote, urlsplit

url = urlsplit(os.environ["DATABASE_URL"])
if url.scheme not in ("postgres", "postgresql"):
    sys.exit("DATABASE_URL must be a PostgreSQL URL")
values = {"PGHOST": url.hostname, "PGPORT": url.port, "PGUSER": url.username,
          "PGPASSWORD": url.password, "PGDATABASE": url.path.lstrip("/")}
for name, value in values.items():
    if value:
        print(f"export {name}={shlex.quote(unquote(str(value)))}")
')" || return 1
    eval "$assignments"
}
