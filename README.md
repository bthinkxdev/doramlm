# Dora LLM

A member network platform with an online store inside it: referral commissions, a binary
placement tree with volume matching and row rewards, cash and token wallets, and manually settled
withdrawals. The site opens on the signed-in person's dashboard; the store is one option in it.

Django 5.2, Django REST Framework, PostgreSQL, Redis, Celery. The interface is Django templates
with plain HTML, CSS and JavaScript.

The project name, logo and member ID prefix are set by an administrator under **Settings**.

> **Before going live** read [the engineering report](docs/ENGINEERING_REPORT.md). Compensation,
> withdrawals and token redemption ship switched off, several integrations have not been verified
> against their real services, and legal review is still required.

## Documentation

| For | Document |
|---|---|
| Everyone deciding about launch | [Engineering report](docs/ENGINEERING_REPORT.md), [test report](docs/TEST_REPORT.md) |
| Developers | [Architecture](docs/ARCHITECTURE.md), [database](docs/DATABASE.md), [API](docs/API.md), [business rules](docs/BUSINESS_RULES.md) |
| Operators | [Deployment](docs/DEPLOYMENT.md), [backup and recovery](docs/BACKUP_RECOVERY.md), [payments](docs/PAYMENTS.md) |
| Staff | [Administrator guide](docs/ADMIN_GUIDE.md), [compensation configuration](docs/COMPENSATION_CONFIGURATION.md) |
| Members | [Member guide](docs/MEMBER_GUIDE.md) |
| Showing it to a client | [Demonstration mode](docs/DEMO.md) (invented members, separate database) |
| History | [Assessment of the original code](docs/ASSESSMENT.md) |

## Local development

Requirements: Python 3.11 or newer and a PostgreSQL 15 or newer server (or the temporary SQLite
mode below). Redis is not needed for development (`USE_LOCAL_SERVICES=True`).

```bash
python -m venv .venv
. .venv/bin/activate                      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt -c requirements.lock
cp .env.example .env                      # then set DATABASE_URL
python manage.py migrate
python manage.py createsuperuser
python manage.py seed_dashboard_roles --user <username> --role SuperAdmin
python manage.py bootstrap_root_member <username> --full-name "Full Name" --mobile 9000000000
python manage.py runserver
```

`.env` holds one `NAME=value` per line. Never commit it, or any database file: both hold keys and
customer data, and `.gitignore` excludes them.

| Address | What it is |
|---|---|
| `/` | Front door: your dashboard, or sign-in |
| `/store/` | Online store (open to shoppers without sign-in) |
| `/portal/` | Member portal |
| `/dashboard/` | Administrator portal |
| `/api/v1/` | JSON API |
| `/health/`, `/health/ready/` | Liveness and readiness |

## Temporary SQLite mode

For looking at the application locally without PostgreSQL. Work on a **copy** of the old
database (kept outside the project); the settings refuse a project file named `db.sqlite3`.

```bash
cp ../doramlm-archive/db.original.sqlite3 db.temp.sqlite3
# in .env:  DATABASE_URL=sqlite:///db.temp.sqlite3
python manage.py migrate
```

Do not take real orders or money in this mode:

* There are no row locks. Writes queue behind one another instead.
* The database does not stop changes to ledger history or locked plan rules, or unbalanced
  journal entries, and does not enforce unique referral rules for all categories.
* Production and staging settings refuse to start.
* The full test suite needs PostgreSQL.

To leave this mode, point `DATABASE_URL` at PostgreSQL again. Data entered in SQLite after the
upgrade is **not** carried over by the import command below, which expects the original store
database.

## Moving data from the old SQLite database

Never point the command at your only copy.

```bash
cp ../doramlm-archive/db.original.sqlite3 /tmp/legacy-copy.sqlite3
python manage.py migrate                                   # into an EMPTY PostgreSQL database
python manage.py import_legacy_sqlite /tmp/legacy-copy.sqlite3 --dry-run
python manage.py import_legacy_sqlite /tmp/legacy-copy.sqlite3
```

The import runs in one transaction, opens the source read-only, checks row counts and money
totals, and does not copy the Razorpay keys that the old application stored in the database.
Copy the `media/` folder separately.

## Checks

```bash
python manage.py test                       # needs PostgreSQL; never calls external services
python manage.py makemigrations --check --dry-run
python manage.py reconcile                  # proves wallet, token and withdrawal records agree
pip-audit -r requirements.lock --no-deps --disable-pip   # known vulnerabilities
```

## Layout

| Folder | Responsibility |
|---|---|
| `config/` | Settings, URLs, WSGI, Celery |
| `core/`, `audit/`, `events/`, `accounts/` | Shared foundation: money, security headers, audit log, outbox, sign-in |
| `catalog/`, `cart/`, `checkout/`, `orders/`, `payments/`, `returns/`, `marketing/`, `cms/` | Store |
| `delivery/`, `indiapost/` | Delivery charges and the India Post courier |
| `delhivery/`, `shipnext/` | Switched off: past shipment records only, visible in the Django admin |
| `members/`, `network/`, `compensation/`, `ledger/`, `tokens/`, `payouts/`, `support/` | Member network and money |
| `portal/`, `dashboard/`, `api/` | Member portal, administrator portal, JSON API |
| `templates/`, `static/` | Interface; the shop's theme is in `static/store/` |
| `deploy/` | Nginx, Gunicorn, systemd and backup scripts |
| `tests_platform/` | Network, money, concurrency, page and security tests |
