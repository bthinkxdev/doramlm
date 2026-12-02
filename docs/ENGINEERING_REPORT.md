# Final engineering report

Dora LLM, 30 November 2026, updated 1 December 2026.

## Status in one paragraph

**Not ready for production.** The store, member portal, administrator portal, network,
compensation, wallets and withdrawals are built and pass their automated and browser tests on a
Windows development machine. The code is ready to be deployed to a **staging** server. Going
live is blocked by: Razorpay not verified in test mode, the Linux deployment never run, real
Redis and email not verified, and no legal or tax approval. Compensation, withdrawals and token
redemption are switched off.

## Action needed now

**The GitHub repository was found to be public with a copy of the customer database, including
live payment keys, in its first commit.** The steps are in
`doramlm-archive/URGENT-public-repository.txt`. Until they are done, treat that data and those keys
as exposed.

## Action needed soon

1. **Rotate exposed secrets.** `Secondkey.pem` (a private key), the original database (which
   stored the Razorpay secret) and a zip of the original project (secrets included) are now in
   `doramlm-archive/`, beside the project folder. `.env` holds real credentials, including an old
   database password in a comment. Rotate all of these and keep them out of any repository.
2. **Run the Docker and Linux checks.** A full drive C: on the development machine prevented
   them on 30 November; it had 18 GB free on 1 December.
3. **Move the development machine to PostgreSQL.** Its `.env` currently uses the temporary
   SQLite mode (`db.temp.sqlite3`, a migrated copy of the original data; see the
   [README](../README.md)). That mode lacks row locks and the database protections, so take no
   real orders or money in it. Production refuses SQLite.

## 1. Original assessment

Full text: [ASSESSMENT.md](ASSESSMENT.md). A Django store (SQLite, Bootstrap, HTMX, 375 tests)
with a sound catalogue and courier integrations, no network features, and serious flaws:

| Severity | Finding | Status |
|---|---|---|
| Critical | Payment callback trusted a posted order id (pay little, mark a large order paid) | Fixed |
| Critical | Payment accepted without credentials or for test-like ids | Fixed |
| Critical | Changed order total with the old Razorpay order still payable | Fixed |
| Critical | 4 digit email code with a bypassable attempt limit, usable for staff accounts | Fixed |
| Critical | Guest checkout rewrote any account matching the email | Fixed |
| Critical | Order, invoice and payment pages readable by anyone with the number | Fixed |
| High | Unsigned webhook; secrets in the database; open redirects; codes in logs; no audit, two-step verification or CSP; private key and data not ignored | Fixed in code (two-step verification was later removed, see 13); secrets still need rotating |
| High | Courier callback open when unconfigured | That courier is now switched off and its callback removed |
| Medium | Order number and stock races, delivery marking payments successful, coupon limits | Fixed |

## 2. Reused

Catalogue, categories, variants, size charts, reviews, search and filters, cart, wishlist,
checkout screens, orders and invoices, coupons and flash sales, returns, the India Post
integration, content management, newsletter, reports, and the dashboard shell.

## 3. Refactored

| Area | Change |
|---|---|
| Payments | Rewritten around server confirmation; new refund model; secrets from the environment |
| Checkout and orders | Server-priced delivery, tokens and attribution, sequence order numbers, separate payment state, locked transitions |
| Accounts | Throttling, six digit hashed codes, sessions, no account claiming |
| Inventory | Movement records, bounded restocking |
| Interface | Bootstrap and HTMX replaced by project CSS and vanilla JavaScript; new brand |
| Settings | Package renamed; separate development, test, staging and production; PostgreSQL required (temporary SQLite mode for local work) |
| Front door | `/` opens the signed-in person's dashboard; the store moved to `/store/` and is one option in each dashboard |
| Dependencies | Django 5.2 LTS and DRF 3.18 after a vulnerability scan |

The project is named Dora LLM; name, logo and member ID prefix are administrator settings.
Rebranding changed names, colours, logo and wording in code and site settings. **Content in your
database and uploads still shows the old brand** (hero banners at least), and the India Post
sender name in `.env` should be checked.

## 4. New modules

`audit`, `events`, `members`, `network`, `compensation`, `ledger`, `tokens`, `payouts`,
`support`, `api`, `portal`, plus `tests_platform` and the deployment scripts.

## 5. Architecture

Modular monolith: Django templates and a versioned API over service layers, PostgreSQL as the
only financial truth, transactional outbox, Celery and Redis for background work. See
[ARCHITECTURE.md](ARCHITECTURE.md).

## 6. Schema and migrations

See [DATABASE.md](DATABASE.md). New tables for the new modules, additive changes to store
tables, triggers for append-only history, balanced journals and locked plan rules, sequences,
and a rebranding data migration. Data moves from SQLite with `import_legacy_sqlite`, rehearsed
with matching counts and totals. Original data was verified unchanged.

## 7. Workflows

See [BUSINESS_RULES.md](BUSINESS_RULES.md): registration and placement, order snapshot,
confirmed payment, referral, binary and row calculation, release, refund reversal, token
redemption, withdrawal and manual settlement.

## 8. Financial design

Integer paise; double entry with database-enforced balance and immutability; member balances
cannot go negative; every posting has a unique key; row locks in a fixed order; corrections are
new entries; reversed money already withdrawn becomes recoverable; tokens kept in their own
ledger; daily reconciliation and an on-demand `reconcile` command. Rounding is always down.

## 9. Payment integration

**Implemented, not verified with Razorpay.** Server order creation, signature and captured
status verification, signed and de-duplicated webhooks, refunds and reconciliation are tested
against substituted responses. See [PAYMENTS.md](PAYMENTS.md) for the test mode checklist.
Cash on delivery works end to end locally. Member payouts are manual by design.

## 10. Administrator portal

Business figures with date filters and export; members, tree and placement correction; identity
and bank checks; plan versions, product eligibility, earnings and processing; wallets,
adjustments, reconciliation, token policy; withdrawals, settlement and export; order money and
refunds; support and announcements; audit trail, background work, staff and roles; and the
existing store management screens. [Guide](ADMIN_GUIDE.md).

## 11. Member portal

Home figures, referral link, direct and sponsor team, binary tree with search and breadcrumbs,
row progress, earnings, cash and token wallets, bank accounts, withdrawals, identity
documents, orders and invoices, notifications, support. [Guide](MEMBER_GUIDE.md).

## 12. Storefront

A quick-commerce layout for household goods: category icons, ADD buttons that become quantity
steppers, a pack picker, a floating cart bar, a delivery PIN and a category rail on listings. No
delivery time is promised, because the courier cannot guarantee one.

Listing, search, filters, product pages and variants, cart, coupons, token redemption for
members, guest and signed-in checkout, order history, tracking and invoices. Retail customers
never join automatically.

## 13. Security

Role permissions enforced server side, member data isolation, CSP
with nonces, CSRF, no cross-origin access, secure cookies and HSTS in production, throttling that
fails closed during a cache outage, field encryption, private content-checked uploads, formula-safe exports, append-only
audit, production settings that refuse weak configuration.

**Staff accounts are protected by a password only.** Two-step verification was removed on
30 November 2026 on the owner's instruction. Anyone who learns an administrator password can
approve compensation plans, adjust wallets and record withdrawals as paid. Use long unique
passwords, give each person the smallest role, turn on the second approver settings if there is
more than one administrator, and reconsider before going live. The two unused database tables that
held authenticator keys remain until the owner agrees to drop them.

Gaps: the Django admin allows inline scripts; the text editor on size charts loads its own parts
from a pinned public path without integrity hashes; no penetration test or formal ASVS review; database role is not split between migration and
runtime; secure off-server backup storage is not set up.

## Audit of 1 December 2026

| Area | Fixed |
|---|---|
| Access and abuse | Django admin sign-in now uses the limited sign-in; API and contact limits no longer trust a forged address header; limits on code resend, password reset, newsletter, contact, checkout and coupons; "verified purchase" reviews require a delivered order; staff sign-out needs a form post; open redirect on the newsletter |
| Injection and leakage | Sales export cannot start a spreadsheet formula; only pinned library versions with integrity hashes may load; partial page updates run only scripts the server vouched for; Django admin hides stored secrets; the settings loader no longer prints `.env` lines |
| Crashes | Unexpected request shapes and values, an expired session cookie on cart and wishlist, missing products, over-long checkout text, the NUL character, the nightly recurring task |
| Broken controls | Resend code, search from a phone keyboard, invoice download and print |
| Accessibility | Names and labels, contrast, tap targets, headings, landmarks, a pause button for moving banners |
| Disclosure fields | Country of origin and manufacturer per product; business name, address and grievance officer in Settings (migrations `catalog.0029`, `core.0030`, add-only) |

Still open: subscriptions (an unfinished part of the original shop: nothing links to it, creating
one fails and its orders could not be paid); policy page wording; disclosure values to be entered.

## 14 and 15. Tests and results

488 automated tests pass. The layout audit and 45 browser checks passed before the dashboard became
the landing page; 58 browser checks passed after it. Details and everything not
tested: [TEST_REPORT.md](TEST_REPORT.md).

## 16. Performance

Timings on a 5,000 member network are in the test report. No load test was run, so the
availability, response time, recovery point and recovery time targets are **unverified**. Nightly
backups give about a 24 hour recovery point, which does **not** meet the suggested 15 minutes.

## 17. Deployment

Nginx, Gunicorn, systemd units for web, worker, scheduler and backup, environment example,
scripts and [guide](DEPLOYMENT.md). Written but **not run on Linux**.

## 18. Backup and recovery

Backup and restore scripts run successfully in a local drill, including tamper detection and
refusal to overwrite ([evidence](BACKUP_RECOVERY.md)). Off-server copies, log archiving and a
drill on the real server remain.

## 19. Remaining defects and limits

| Item | Effect |
|---|---|
| Delivery is marked only by India Post updates | Delhivery and Ship Next are switched off, and the India Post settings in use point at its test server. Until production India Post access is set up, no order can be marked delivered, so cash on delivery and commission cannot be recorded |
| Orders already given to Delhivery or Ship Next receive no more updates | 10 orders in the current database were with Ship Next. They show no courier or tracking; entering an India Post barcode moves one to India Post |
| Token discount is shown as a line under the input, not in the order summary, until the order is placed | Cosmetic; the charged amount is correct |
| Policy pages keep the old store's terms, including "We do not offer refunds" and a return shipping charge | Contradicts platform refunds and likely consumer rules; rewrite before launch |
| With Redis unreachable, sign-in fails and each queued task adds up to about 1 s | By design for limits; restore Redis |
| Rotating `SECRET_KEY` weakens duplicate bank account detection | Existing data stays readable |
| Style findings remain in older modules | No behaviour impact |
| The colour and font fields under Settings are saved but not applied to any screen | Changing them has no effect |

## 20. External dependencies

| Needed | For |
|---|---|
| Razorpay test and live keys, webhook secret | Online payment |
| Ubuntu server, domain, DNS, TLS certificate | Deployment |
| PostgreSQL and Redis | Runtime |
| SMTP provider | Verification, password reset, notices |
| SMS provider | Phone codes (disabled until integrated) |
| India Post production access and callback token | Shipping and delivery status |
| Off-server storage, monitoring, error reporting | Operations |

## 21. Legal and compliance blockers

No compliance claim is made. Before activating any earning, obtain written professional advice on:

* Consumer Protection (Direct Selling) Rules, 2021, including registration, member agreements,
  cooling-off, refunds, grievance officer and disclosures
* Prize Chits and Money Circulation Schemes (Banning) Act, 1978, especially binary and row
  rewards
* Digital Personal Data Protection obligations, consent and retention of identity documents
* GST on sales, tax deducted on commissions, invoicing
* Accounting treatment of tokens
* Payment provider acceptance of the business model

The member agreement version is `draft-1`; no agreement text has been approved.

## 22. Requirements not complete

| What is incomplete | Why | Missing | What remains |
|---|---|---|---|
| Razorpay test mode verification | No credentials were used | Test keys and authorisation | Run the checklist, fix findings |
| Production deployment | No Linux environment available | Server, domain, certificate | Deploy to staging and verify |
| Real Redis | Not installable here without risking drive C | Redis | Repeat the outage run |
| Email, SMS, couriers live | No accounts used | Provider accounts | Integrate SMS; verify each |
| GST and tax invoices | Tax rules are a business and accountant decision | Rates, HSN codes, GSTIN, format | Product tax settings, invoice breakup, tax reports. Only a flat withholding rate on withdrawals exists. |
| Tree: expand and collapse in place, team count on each node | Built as drill-down with counts for the selected member | Nothing | Add per node counts and in-place expansion |
| Registering another person from the member portal | Members share a referral link | Product decision | A sponsor-assisted form; `registered_by` is set only for administrator entry by a member |
| Commission paid as tokens, or per transaction type rules | Referral and binary pay cash; tokens only for row rewards | Approved rules | Extend plan settings |
| Company-wide payout ceiling; separate daily and weekly caps together | Caps are per level, per order and per matching cycle | Approved rules | Add global limit |
| Separate "processing" and "packed" order states | Existing states "confirmed" and "ready to ship" are used | Business need | Add states if required |
| Off-server and point-in-time backups | Needs infrastructure | Storage | Configure copies and log archiving |
| Load, penetration and accessibility testing | Need a production-like environment or specialists | Staging, testers | Perform and fix |
| Repeatable browser test suite in the codebase | The temporary browser scripts depended on local rehearsal data | Seed data and a CI browser | Move them into the repository with their own fixtures |
| Legal approval | External | Counsel, accountant | See section 21 |

## Decisions made without instruction

| Decision | Reason |
|---|---|
| Member ids start `DL` | Matches the name given by the owner; changeable in Settings |
| Proposed 5, 4, 3, 2, 1% rates not preloaded | They are not approved |
| Compensation, withdrawals and tokens off by default | Require approval and configuration |
| Buying never creates a membership; own purchases count for the member | Retail and network kept distinct |
| Row rewards for mere sign-ups refused | Reduces recruitment-reward risk; not a legal opinion |
| Second approver rules off by default, configurable | Single administrator businesses |
| Delhivery and Ship Next code removed, records kept | The owner asked for both to be off and absent from every screen except the Django admin. The earlier code is in `doramlm-archive/` |
| The post office list at checkout now serves India Post | Keeps the checkout customers had |
| The shop shows no delivery time such as "10 minutes" | It would be a promise India Post delivery cannot keep |
