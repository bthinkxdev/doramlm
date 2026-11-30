# Existing System Assessment (before modification)

Date: 2026-11-30. Method: source reading, read-only database inspection, and a test run.
A verified zip of the untouched project is in `doramlm-archive/original_yarnguy_20261130.zip` (beside the project folder).

## 1. Architecture
Django modular monolith ("Yarn Guy", earlier Floward / Desert Star), server-rendered templates,
Bootstrap 5 + HTMX, SQLite for local data, Celery. Layering: `models / selectors / services / views`.
Not a git repository. Baseline: **375 existing tests pass on PostgreSQL 17** (network blocked).

## 2. Functional modules
core, accounts, catalog, cart, checkout, orders, payments, delivery, recurring, marketing, cms,
notifications, reports, dashboard (custom admin), delhivery, indiapost, shipnext, returns.

Existing data: 10 users, 24 products, 70 variants, 57 images, 61 orders, 71 order lines,
67 payment transactions, 36 MB media. No foreign-key violations, no duplicate emails.

## 3. Reuse decision
| Area | Decision |
|---|---|
| Catalog, variants, cart, coupons, CMS, shipping integrations, returns, reports | Reuse |
| Orders | Reuse; add payment state, sequence numbering, paid/refunded events |
| Inventory | Reuse; fix aggregate race, add movement ledger |
| Checkout | Refactor (security and amount integrity) |
| Razorpay adapter, payment callback | Rewrite |
| Customer auth (OTP, password reset) | Harden |
| Dashboard | Reuse as the admin portal; add MLM sections and granular permissions |
| Bootstrap, HTMX, third-party UI scripts | Replace with vanilla CSS/JS (stack rule) |
| MLM, wallets, ledger, payouts, audit, MFA, API | New (none existed) |

## 4. Existing APIs
No DRF, no versioned API. A few ad-hoc JSON responses in `accounts`.

## 5. Payment implementation
`PaymentTransaction` + `RazorpayWebhookEvent`. The webhook handler (event dedup, amount and
currency checks, row locks) is sound. The browser callback and adapter are not (below).
Refund methods return success without calling any provider.

## 6. Security findings (confirmed by reading the code)
| ID | Severity | Finding |
|---|---|---|
| C1 | Critical | Razorpay callback trusts a posted `order_id` not bound to the signature: pay a cheap order, mark an expensive one paid. |
| C2 | Critical | Signature check returns True without a secret; capture returns True without credentials or for `pay_test_` ids; order creation falls back to a fake id. |
| C3 | Critical | A pending order's total can be changed while its older Razorpay order stays payable; confirmation never compares amount to the order total (underpayment). |
| C4 | Critical | 4-digit email OTP with non-atomic attempt counter works for staff and superuser accounts (login and password reset). |
| C5 | Critical | Guest checkout with any email attaches to and rewrites that account (name, phone, address). Combined with phone-OTP login this is account takeover. |
| C6 | Critical | Order confirmation and payment pages expose any order's PII by sequential id; any signed-in user can open guest invoices. |
| H1 | High | Generic `/payments/webhooks/<gateway>/` accepts unsigned events when no secret is set. |
| H2 | High | Razorpay key and secret are stored in plain text in the database (rows are populated) and editable in the dashboard. |
| H3 | High | Open redirects on customer and dashboard login (`next`). |
| H4 | High | OTP codes and message bodies are written to application logs. |
| H5 | High | No audit log, no admin MFA, no dashboard login rate limit, no CSP. |
| H6 | High | `Secondkey.pem` (RSA private key) in the project root; `db.sqlite3` and media are not git-ignored. |
| M1 | Medium | Order numbers use max+1 (race). Product stock aggregate can lose updates across variants. |
| M2 | Medium | Marking an order delivered marks its payment successful; cancelling overwrites a successful payment status. |
| M3 | Medium | Coupon limits are not re-checked under lock and do not apply to guests. |
| M4 | Medium | Ship Next callback is open when its token is unset. |

## 7. Technical debt
Money in `Decimal` rupees (kept; converted exactly to paise at the ledger boundary). Business
logic in large views (checkout). Dead adapters (card, Apple/Google Pay, Qatar). Currency
fallbacks to QAR/AED. Three database migrations applied locally with no file
(`cart.0003_*`, `core.0005_kerala_*`, `delivery.0005_kerala_*`) and three files not applied.

## 8. Missing functionality
Members, sponsor and binary trees, row qualification, compensation plans, commissions, business
volume, cash ledger, token wallet, payouts, KYC, real refunds, support tickets, PostgreSQL setup.

## 9. Integration requirements
Orders publish durable `paid` / `refunded` events (transactional outbox). Compensation consumes
them idempotently. Products carry commission configuration, snapshotted on order lines.
Retail customers never receive a network record.

## 10. Breaking changes
* Project package renamed `yarn_guy` -> `config` (update `DJANGO_SETTINGS_MODULE` on servers).
* PostgreSQL required; SQLite only as the source of the one-time data transfer.
* Razorpay credentials read from environment only. **Move them before taking payments, and rotate them.**
* Staff must enrol TOTP MFA. Staff and members can no longer sign in by email OTP.
* `/payments/webhooks/<gateway>/` removed.

## 11. Migration strategy
Additive migrations only; no column or table is dropped. The original `db.sqlite3` is never
written: a copy is migrated, exported and loaded into an empty PostgreSQL database, then row
counts and totals are compared.

## 12. Risks
Compensation legality is unreviewed (all plans ship disabled). GST/TDS treatment needs an
accountant. Courier and Razorpay behaviour can only be verified against their test accounts.
