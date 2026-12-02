# Deployment (Ubuntu 24.04, Nginx, Gunicorn, systemd)

> These files have **not** been run on a Linux server. Gunicorn, Nginx and the systemd units are
> unverified; follow this on a staging server first. The backup and restore scripts and the Celery
> worker and scheduler were exercised on Windows (see the [test report](TEST_REPORT.md)).

## 1. Packages and folders

```bash
sudo apt update
sudo apt install python3-venv python3-dev postgresql redis-server nginx certbot
sudo adduser --system --group --home /srv/dora dora

sudo install -d -o root  -g www-data -m 0755 /srv/dora /srv/dora/app
sudo install -d -o dora -g www-data -m 0750 /srv/dora/data
sudo install -d -o dora -g www-data -m 2750 /srv/dora/data/media
sudo install -d -o dora -g dora    -m 0700 /srv/dora/data/private_media
sudo install -d -o dora -g dora    -m 0700 /var/backups/dora
sudo install -d -o root  -g www-data -m 0750 /etc/dora
```

Copy the code into `/srv/dora/app`. Do **not** copy `.env`, any `*.sqlite3` file, `media/`,
`private_media/`, `*.pem`, `_backup/`, `.localdev/` or `.venv/`.

## 2. Database and Redis

```bash
sudo -u postgres createuser --pwprompt dora
sudo -u postgres createdb --owner dora dora
```

Keep PostgreSQL and Redis listening on localhost only. Redis holds queued work: enable
persistence (`appendonly yes`) and set `maxmemory-policy noeviction`.

## 3. Python

```bash
sudo python3 -m venv /srv/dora/venv
sudo /srv/dora/venv/bin/pip install --upgrade pip setuptools     # the bundled versions have known flaws
sudo /srv/dora/venv/bin/pip install -r /srv/dora/app/requirements.txt -c /srv/dora/app/requirements.lock
```

## 4. Environment

Create `/etc/dora/dora.env` from `.env.example` (`root:www-data`, mode `0640`). At minimum:

```
DJANGO_SETTINGS_MODULE=config.settings.prod
DEBUG=False
SECRET_KEY=<at least 40 random characters>
FIELD_ENCRYPTION_KEYS=<Fernet key>
ALLOWED_HOSTS=shop.example.com
CSRF_TRUSTED_ORIGINS=https://shop.example.com
SITE_URL=https://shop.example.com
DATABASE_URL=postgres://dora:<password>@127.0.0.1:5432/dora
REDIS_URL=redis://127.0.0.1:6379/0
CELERY_BROKER_URL=redis://127.0.0.1:6379/1
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/2
MEDIA_ROOT=/srv/dora/data/media
PRIVATE_MEDIA_ROOT=/srv/dora/data/private_media
EMAIL_HOST=…
```

Quote values that contain spaces. Store a copy of `SECRET_KEY` and `FIELD_ENCRYPTION_KEYS` in a
password manager, separate from the backups. Production refuses to start with a weak secret key,
no encryption key or a `*` host.

## 5. Prepare the application

```bash
cd /srv/dora/app
manage() { sudo -u dora -g www-data bash -c 'set -a; . /etc/dora/dora.env; set +a; exec /srv/dora/venv/bin/python manage.py "$@"' _ "$@"; }

manage check --deploy
manage migrate --plan
manage migrate
sudo bash -c 'set -a; . /etc/dora/dora.env; set +a; /srv/dora/venv/bin/python manage.py collectstatic --noinput'
sudo chmod -R g+rX,o+rX staticfiles
```

New installation:

```bash
manage createsuperuser
manage seed_dashboard_roles --user <username> --role SuperAdmin
manage bootstrap_root_member <username> --full-name "Full Name" --mobile 9000000000
```

Moving from the old store: see section 9.

## 6. Services

```bash
sudo cp deploy/systemd/dora-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dora-web dora-worker dora-beat dora-backup.timer
systemctl status dora-web dora-worker dora-beat
```

Run **one** scheduler only.

## 7. Nginx and TLS

Obtain the certificate first (the site file refers to it):

```bash
sudo systemctl stop nginx
sudo certbot certonly --standalone -d shop.example.com
sudo cp deploy/nginx/dora-proxy.conf /etc/nginx/snippets/
sudo cp deploy/nginx/dora.conf /etc/nginx/sites-available/dora      # edit the domain
sudo ln -s /etc/nginx/sites-available/dora /etc/nginx/sites-enabled/dora
sudo nginx -t && sudo systemctl start nginx
```

For renewals use the webroot `/var/www/letsencrypt` named in the site file.
Allow only ports 22, 80 and 443 through the firewall.

HSTS is on with `includeSubDomains` and `preload`. If any subdomain is not served over HTTPS, set
`SECURE_HSTS_SECONDS=3600` until it is.

## 8. Verify

```bash
curl -fsS https://shop.example.com/health/ready/
manage reconcile
journalctl -u dora-web -u dora-worker -u dora-beat --since "10 min ago"
```

Readiness should report `database`, `cache` and `background_worker` as `ok` within two minutes.
Then sign in, place a test order, complete the
[Razorpay checklist](PAYMENTS.md), send a test email and run a
[restore check](BACKUP_RECOVERY.md).

Monitor: `/health/ready/` (alert on 503 and on `background_worker: not_seen`), `CRITICAL` log
lines (reconciliation), dead background work, disk space and backup age. Set `SENTRY_DSN` for
error reporting if wanted.

## 9. Cutover from the old store

1. Rehearse on staging with a copy of the data.
2. Put the old site into maintenance so no new orders arrive.
3. Back up the old `db.sqlite3` and `media/`. Keep the old server untouched.
4. Into the empty, migrated database:
   `manage import_legacy_sqlite /path/to/copy.sqlite3 --dry-run`, then without `--dry-run`.
5. Copy `media/` to `/srv/dora/data/media/` and restore the ownership above.
6. Create or confirm the Super Admin, roles and root member.
7. Set new Razorpay keys and point the Razorpay and India Post callbacks at the new server.
8. Replace old brand content in the portal: logo, hero slides, social links, contact details, the
   India Post sender name, policy pages and any uploaded images that show the old name.
9. Switch DNS.

Everyone must sign in again; passwords carry over.

**Rolling back the cutover:** before the new site has taken orders, point DNS back to the old
server. After that, returning loses the new orders and payments, so fix forward instead.

## 10. Releasing an update

1. `sudo systemctl start dora-backup` and confirm it succeeded.
2. Keep a copy of the current code folder.
3. Copy in the new code, install requirements, read `manage migrate --plan`.
4. `manage migrate`, `collectstatic`, restart the three services.
5. Verify as in section 8.

**Rollback:** restore the previous code folder and restart. If the release's migrations are not
compatible with the older code, restore the pre-release backup into a new database and switch to
it, accepting that later transactions are lost. Never reverse financial migrations on live data.

## Audit trail tamper check

Release with the audit hash chain: `migrate` adds two columns to `audit_auditlog` and one permission list change
(no data is rewritten and the append-only trigger is untouched). Afterwards run
`manage verify_audit_chain`; it should end with "The audit trail verifies." Run it again after every restore
from backup and monthly. Entries written before the release have no fingerprint and are not covered.
