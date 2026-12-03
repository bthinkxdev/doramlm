# Demonstration mode

For showing the platform to a client with a busy, believable network, without putting invented
people into the real database and without showing real customers.

Everything in demonstration mode lives apart from real data:

| | Real | Demonstration |
| --- | --- | --- |
| Settings | `config.settings.dev` / `prod` | `config.settings.demo` |
| Database | the one in `.env` | `db.demo.sqlite3` |
| Pictures | `media/` | `demo_media/` |
| Private documents | `private_media/` | `demo_private_media/` |
| Payment, courier, email, analytics | as configured | credentials blanked, nothing can be reached |

`seed_demo` refuses to run unless the demonstration settings are active, the database is a
demonstration one, and it holds no members yet. It cannot add anything to real data.

## Run it

From the project folder, in one terminal (PowerShell shown):

```powershell
$env:DJANGO_SETTINGS_MODULE = "config.settings.demo"
python manage.py migrate
python manage.py seed_demo --password "choose-a-demo-password"
python manage.py runserver
```

Omit `--password` to get a random one, printed once at the end. Every demo account shares it.
`--members` (8 to 300, default 48), `--days` (14 to 180, default 60) and `--seed` (same seed, same
people) change the size and shape. It takes about a minute.

Sign in at `/dashboard/login/` as `admin` (the company owner and root member) or `operations` (a second
staff account, used for reviews and withdrawals). Members sign in at `/accounts/login/` with the
usernames the command prints, for example `kiran.menon`.

To start over, stop the server, delete `db.demo.sqlite3`, `demo_media` and `demo_private_media`, and
run the commands again. Nothing else is touched.

## What you will see

- A binary tree of members with their pictures, short names for members and full names for staff.
- Sponsors and placements that follow the same rules as production, including spill-over.
- About 170 paid orders moving through confirmed, shipped and delivered, with delivery addresses.
- Joining bonuses (₹100 when a referred member buys their first starter kit), weekly pair income
  (₹100 per pair, paid on Mondays) and repurchase level income (5 / 4 / 3 / 2 / 1 percent over five
  levels, settled monthly), each in a member's wallet, either still pending or released.
- Identity checks (some approved, some rejected, some waiting), approved bank accounts, and
  withdrawals at different stages with reference numbers and receipts.
- Support requests with replies, and the full audit trail.

## What is real and what is invented

**Calculated by the platform, from the invented activity:** every commission, pair count,
wallet balance, withdrawal fee and tax, the ledger and its reconciliation. The seeder
does not write money; it signs members up, places orders and confirms payments through the same
services production uses, with the clock set back so each event falls on its own day.

**Invented:** the people (names, mobile numbers, `example.com` addresses, towns and PIN codes),
their drawn portraits (no real person's photograph is used), the payments, bank accounts, identity
documents (labelled "sample"), settlement references (prefixed `DEMO`), and the plan itself.

**The plan is not a recommendation.** Its rates (joining ₹100, pairs ₹100 with 50 a week, repurchase 5 / 4 / 3 / 2 / 1 percent,
a 2 percent withholding) are placeholders so the screens have
something to show. Its legal reference reads "DEMO-ONLY". Real rates need your own legal and tax
advice before any real plan is activated.

## Profile pictures

Members can add or remove their own picture on the **Account** page (JPG, PNG or WebP up to 3 MB,
at least 64 pixels). It is checked, cropped square and re-saved, so location data in a phone photo is
dropped. Uplines see the picture in the tree; the file name is random.

## Adding the network to the database you already use

When the client should see the demonstration inside the normal site (same login, same pages), add the
invented network to the current database instead of a separate one:

```powershell
python manage.py migrate
python manage.py seed_demo --into-existing --password "choose-a-member-password"
```

It only adds. Existing customers, orders, products, settings and accounts are not changed; it was
checked against a backup copy record by record. It also:

- makes your existing administrator account the root member (its password is not changed or shown);
- adds an account `demo.operations` that nobody can sign in as, used only to record who reviewed
  identity checks and withdrawals;
- adds the household products (Cleaning, Laundry, Kitchen, Home Care Kits) to the shop, so real visitors
  will see them too;
- creates and activates the **Dora Demo Plan** (invented rates, legal reference "DEMO-ONLY") and, if
  withdrawals were off, turns them on with demonstration limits. **While that plan is active, genuine
  purchases by these members earn commission.** Retire it under Compensation when the demonstration
  is over;
- never sends anything out: no courier booking, no advertising event, no email, and it only handles
  its own background events.

### A tidy network for a presentation

```powershell
python manage.py seed_demo --into-existing --presentation --members 15 --days 45 --password "choose-a-member-password"
```

Instead of random people it creates the administrator (the root member) and **Member 1, Member 2 and so on**
(`member1`, `member2`, ... all with the password you choose). They fill a full binary tree level by level,
left first, and each is referred by the member above them, so referral levels and the tree agree. Everyone
buys the starter kit the day they join, so everyone is activated and pairs, joining bonuses and repurchase
income all appear. There are no identity checks, bank accounts, withdrawals or support tickets. 15 members
give exactly the first four levels (1 + 2 + 4 + 8). It needs a database with no members and no active
compensation plan.

It refuses to run if the database already has members (so it cannot run twice) or if a plan is already
in force. **Back the database up first.** Members sign in with the password you chose (at least 10
characters; a weak one is refused before anything is written).

A run that is interrupted part-way is not resumable and leaves a partial network that blocks a second run.
Restore the backup and run it again.

### Putting the same data on another server

The database and the uploaded pictures are deliberately not in Git: this project's repository is
public and the database holds customers' names, addresses and orders. To get the same demonstration
on the development server, pull the code there, then run the three commands above on that server's
database. The same people and pictures are created (`--seed` fixes them); dates are counted back from
the day it runs. To copy this machine's data exactly instead, send `db.temp.sqlite3` and the `media`
folder over a private channel (not Git); that replaces the server's data, so back it up first.
