#!/usr/bin/env bash
# Back up the database and uploaded files into a new, timestamped folder.
#
#   DATABASE_URL        required
#   BACKUP_DIR          required; each run creates BACKUP_DIR/<UTC timestamp>/
#   MEDIA_DIR           optional folder of public uploads
#   PRIVATE_MEDIA_DIR   optional folder of identity documents and payout proofs
#   RETENTION_DAYS      optional; when set, complete backups older than this are deleted
#
# Encryption keys (FIELD_ENCRYPTION_KEYS) are deliberately NOT included. Without them the
# encrypted bank details cannot be read, so store them separately.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$here/lib.sh"

: "${BACKUP_DIR:?Set BACKUP_DIR}"
umask 077
load_database_env

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
work="$BACKUP_DIR/$stamp.partial"
final="$BACKUP_DIR/$stamp"
[ ! -e "$final" ] || { echo "Backup $final already exists." >&2; exit 1; }
mkdir -p "$BACKUP_DIR"
mkdir "$work"

pg_dump --format=custom --no-owner --file="$work/database.dump"
pg_restore --list "$work/database.dump" > /dev/null   # fails if the archive is unreadable

archive() {
    local folder="$1" name="$2"
    [ -n "$folder" ] && [ -d "$folder" ] || { echo "No folder for $name; skipped."; return 0; }
    tar -czf "$work/$name.tar.gz" -C "$folder" .
    tar -tzf "$work/$name.tar.gz" > /dev/null
}
archive "${MEDIA_DIR:-}" media
archive "${PRIVATE_MEDIA_DIR:-}" private_media

(cd "$work" && sha256sum -- * > SHA256SUMS)
mv "$work" "$final"
echo "Backup written to $final"

if [ -n "${RETENTION_DAYS:-}" ]; then
    [[ "$RETENTION_DAYS" =~ ^[1-9][0-9]*$ ]] || { echo "RETENTION_DAYS must be a positive number." >&2; exit 1; }
    # Only folders this script created (timestamp names with a checksum file) are removed.
    find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '????????T??????Z' -mtime "+$RETENTION_DAYS" |
        while IFS= read -r old; do
            if [ -f "$old/SHA256SUMS" ]; then
                rm -rf -- "$old"
                echo "Removed old backup $old"
            fi
        done
fi
