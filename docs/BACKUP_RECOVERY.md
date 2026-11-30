# Backup and recovery

## What is backed up

`deploy/scripts/backup.sh` writes one timestamped folder containing:

| File | Contents |
|---|---|
| `database.dump` | PostgreSQL custom format dump |
| `media.tar.gz` | Public uploads |
| `private_media.tar.gz` | Identity documents and payout proofs |
| `SHA256SUMS` | Checksums |

A folder ends in `.partial` until every step succeeded.

**Not included, store separately:** `FIELD_ENCRYPTION_KEYS` (without it bank and identity numbers
cannot be read), `SECRET_KEY`, the environment file, TLS certificates. Redis is not backed up; the
database outbox holds the work that matters.

## Schedule

`dora-backup.timer` runs nightly at about 01:45 into `/var/backups/dora`. Worst case data loss
is therefore about 24 hours. Set `RETENTION_DAYS` to delete older complete backups; by default
nothing is deleted. For less data loss add PostgreSQL write-ahead log archiving (not configured).

**Copy backups off the server.** This is not automated: send each folder to separate, encrypted,
access controlled storage. Backups contain personal and financial data.

Run one now:

```bash
sudo systemctl start dora-backup && journalctl -u dora-backup -n 20
```

## Restore check (monthly)

Loads a backup into a **new** database and verifies it. It refuses the live database name and any
existing database.

```bash
sudo -u postgres psql -c 'ALTER ROLE dora CREATEDB;'    # revoke afterwards
set -a; . /etc/dora/dora.env; set +a                   # as a user allowed to read the backup
MANAGE="/srv/dora/venv/bin/python manage.py" \
  bash deploy/scripts/restore_check.sh /var/backups/dora/<stamp> dora_restore_check /tmp/dora-files
sudo -u postgres psql -c 'ALTER ROLE dora NOCREATEDB;'
```

It checks the checksums, restores, prints row counts and totals, confirms there are no pending
migrations and reconciles the ledgers. Drop `dora_restore_check` and delete the unpacked files
when done.

## Recovering after a loss

1. Stop `dora-web`, `dora-worker` and `dora-beat`.
2. Keep the damaged database and folders; do not overwrite them.
3. Run the restore check into a new database, for example `dora_recovered`, with a new files
   folder.
4. Point `DATABASE_URL`, `MEDIA_ROOT` and `PRIVATE_MEDIA_ROOT` at the restored copies and fix
   ownership as in the [deployment guide](DEPLOYMENT.md).
5. Start the services; check readiness and `manage reconcile`.
6. Reconcile the gap: compare Razorpay payments and refunds, and bank transfers for withdrawals,
   made after the backup time, and re-record them through the portal. Order and member numbers
   issued after the backup may be issued again.

## Drill evidence

Run on 30 November 2026 on the development machine (Windows, PostgreSQL 17) against a rehearsal
database, not a production system:

| Check | Source | Restored |
|---|---|---|
| Applied migrations | 169 | 169 |
| Users | 35 | 35 |
| Orders, total | 84, ₹77,291.00 | 84, ₹77,291.00 |
| Payment records, total | 90, ₹80,435.00 | 90, ₹80,435.00 |
| Members | 9 | 9 |
| Ledger lines | 78 | 78 |
| Public files | 179 | 179 |
| Private files | 21 | 21 |

Pending migration check and reconciliation passed on the restored copy. A backup with one changed
byte was rejected before any database was created. Restoring over an existing database, and onto
the source database, were both refused. Retention removed only an old, complete backup folder.
The backup took about 2 seconds at this size; recovery time for production volumes is unmeasured.
