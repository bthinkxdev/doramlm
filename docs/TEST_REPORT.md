# Test report

30 November 2026. Everything below was executed on the development machine: Windows 11,
Python 3.11.9, PostgreSQL 17.6, Django 5.2.19, Microsoft Edge (headless, driven by Playwright).
Nothing was run on a Linux server or against a live external service.

## Summary

| Check | Result |
|---|---|
| Original application's tests, before any change, on PostgreSQL | 375 passed |
| Final automated suite (`manage.py test`) | **446 passed, 0 failed** |
| Models and migrations in step (`makemigrations --check`) | No changes detected |
| Production configuration (`check --deploy`) | No issues |
| Known vulnerable dependencies (`pip-audit`) | None after upgrading (14 findings in Django 5.1.15 and DRF 3.16.1 before) |
| Lint, real findings (`flake8 --select=F,E9`) | None (the unused imports left in older modules were removed in the cleanup). Style findings remain. |
| Layout audit: 40 screens at 320, 390, 768 and 1280 px | 160 checks: no horizontal overflow, console error, CSP violation or non-200 response |
| Browser click-through at 390 and 1280 px | 45 of 45 passed |
| Backup and restore drill | Passed |

The production configuration check used temporary generated secrets, not real ones. One change
made after the last browser run (recording the registrar when an administrator enters a member)
was verified by the automated suite only.

## Automated suite

263 tests belong to the store and courier apps (catalogue, cart, checkout, orders, payments,
returns, dashboard, India Post, core). Where the old behaviour was
insecure the tests were rewritten to require the secure behaviour (payment callback, webhook
handling). Courier and payment providers are substituted;
outbound network access is blocked during tests.

183 tests are new (`tests_platform/`):

| File | Tests | Covers |
|---|---|---|
| `test_network.py` | 16 | Registration and rollback, placement, database constraints, moves, privacy, bounded depth |
| `test_compensation.py` | 37 | Plan lifecycle and locking, referral levels, binary matching, caps, carry forward, refunds, rows |
| `test_wallets.py` | 19 | Double entry, triggers, recovery of withdrawn money, adjustments, token lots, checkout redemption |
| `test_payouts_payments.py` | 23 | Withdrawal states, evidence rules, payment integrity, webhooks, refunds, outbox, reconciliation |
| `test_concurrency.py` | 9 | Parallel threads on real PostgreSQL transactions |
| `test_security.py` | 33 | The original vulnerabilities, sign-in, API authorisation, headers, audit, outage behaviour |
| `test_detached_couriers.py` | 9 | Switched-off couriers: no callbacks, bookings or screens; Django admin records |
| `test_quick_commerce.py` | 15 | The ADD button's cart endpoint (stock, input, CSRF, isolation), categories, icons and product cards |
| `test_pages.py` | 10 | Every portal and admin screen renders, role access, workflows through the interface |
| `test_front_door.py` | 12 | Landing on the right dashboard, the store inside it, project name and member ID prefix |

### Concurrency

| Scenario | Outcome |
|---|---|
| 40 requests for one binary position | Exactly one placed |
| 16 simultaneous registrations | All placed in distinct positions |
| Parallel withdrawals | No overspend |
| Two administrators acting on one withdrawal | One transition applies |
| Same and different webhooks for one payment | Fulfilled once |
| Last unit of stock | Sold once |
| Parallel token redemptions | No overspend |
| Parallel refunds | Never exceed the payment |
| Parallel row evaluation | One reward |

### Failure handling

| Failure | Evidence |
|---|---|
| Database rollback during registration or placement | Automated: nothing partial remains |
| Handler failure, retry, dead letter, requeue | Automated |
| Rolled back change publishes no event | Automated |
| Broker unavailable | Automated, and run for real (below) |
| Payment provider timeout | Automated: no payment or reservation left; refund retry adopts the earlier submission |
| Invalid or repeated webhook | Automated |
| Partial refund | Automated: proportional, never exceeding what was captured |
| Failed bank transfer | Automated: money stays reserved for retry |
| Email failure | Covered by the generic outbox retry; no test against a mail server |

## Temporary SQLite mode

Added afterwards for local work. On SQLite, 531 tests ran (the 9 concurrency tests were left
out): 523 passed and 8 failed as expected.
Seven check database protections that SQLite does not have; one expects production settings to
fail on a weak secret, but they now refuse SQLite first. A migrated copy of the original data
served 231 pages with one expected 404 (a share page opened without its link), continued the
order numbers, registered members and reconciled.

## Front door, new name and cleanup

After the dashboard became the landing page, the store moved to `/store/`, the project was renamed
and obsolete files were removed: 540 of 540 passed on PostgreSQL, and 58 browser checks at 320,
390 and 1280 px (sign-in, landing per user, the store menu group, store overview and chart,
settings, the way into the store and back, sign-out from the store) found no problem. The earlier
layout audit and click-through below were run before this change and were not repeated.

## After removing two-step verification and two couriers

431 of 431 passed on PostgreSQL. The count is lower than before because the Delhivery
and Ship Next tests were removed with their code. On SQLite 422 ran (without the concurrency tests) and only the 8 expected differences failed.
A copy of the current data served 214 dashboard and shop pages with no server error, and the
inline scripts on them passed a syntax check. No browser run was repeated for this change, and the
earlier outage, layout and click-through runs predate it.

## After the storefront redesign

446 of 446 passed on PostgreSQL. On SQLite 437 ran and only the 8 expected differences failed.
134 browser checks at 320, 390 and 1280 px, with sample household products on a throwaway copy of
the data, found no problem: ADD and quantity buttons, stock limit, pack picker, cart drawer
staying in step, wishlist, delivery PIN filling the checkout, search, categories, sorting, the
product page, sideways scrolling and console errors. The post office lookup was answered by a
local substitute. The screenshots were also reviewed by eye, which led to fixes that were then
checked again. Other browsers and real phones were not tried.

## Worker and outage run

A real Celery 5.7 worker and scheduler ran with the project's schedule (two jobs sped up). No
Redis server was available, so a Redis protocol stand-in (`fakeredis` TCP server) served as
broker and cache. **This is not a test against Redis.**

| Step | Result |
|---|---|
| Paid order with worker running | Commissions created by the worker |
| Paid order with worker stopped, then restarted | Work waited, then completed |
| Broker stopped: place an order and confirm its payment | Both succeeded; confirmation took 5.3 s on Windows; follow-up waited in the outbox |
| Broker restored | Backlog processed, one commission set per order, ledgers reconciled, readiness `ok` |

The first broker-down run failed: queueing a task blocked about 60 seconds and then rolled the
payment back. Fixed before the results above.

## Browser checks

Click-through: add to cart, cart drawer and page, guest cash on delivery twice, signed-in
checkout, search, carousel, mobile menu, filter and category panels, image viewer, wishlist,
order history, binary tree navigation and privacy, withdrawal request, overdraw refusal, admin
approval to settlement with proof, cash collection and refund, admin navigation, two-step
enrolment and a recovery code (both since removed). Token redemption at checkout was checked separately. The
external PIN code lookup was answered by a local substitute.

## Data migration rehearsal

The original SQLite data was imported into PostgreSQL: 47 tables, matching row counts and
totals (orders ₹39,916.00, order lines ₹34,866.00, payments ₹43,060.00, product stock 1,632,
variant stock 632, prices ₹10,887.00). All 335 pages crawled on the imported data returned 200
(run before the later fixes). The original `db.sqlite3` and all 179 media files were verified
unchanged afterwards by checksum.

## Timings

A synthetic, balanced network of 5,000 members. One user, no concurrency, local database,
background tasks run in-process, fast test password hashing. **Not a load test.**

| Operation | Result |
|---|---|
| Registration with placement and activation | about 52 ms, flat from 1,000 to 4,000 members |
| Order creation plus payment confirmation and commissions | about 201 ms per order |
| Binary matching, 5,000 members | 3.4 s (one member at a time, so grows with members) |
| Ledger reconciliation | 0.43 s |

| Screen or query (top of the network) | Median | Worst | Database queries |
|---|---|---|---|
| Tree, 2 rows | 11.5 ms | 12.3 ms | 6 |
| Tree, 4 rows | 14.1 ms | 15.9 ms | 6 |
| Team counts | 5.9 ms | 6.6 ms | 2 |
| Member home | 37.8 ms | 40.3 ms | 30 |
| Member network | 35.8 ms | 36.6 ms | 16 |
| Member wallet | 22.5 ms | 25.7 ms | 21 |
| Admin dashboard | 35.1 ms | 38.4 ms | 30 |
| Admin member list | 32.3 ms | 33.1 ms | 14 |

A request for 99 rows was limited to 4 (10 queries, 5.8 KB).

## Full audit, 1 December 2026

Testing of the interface, behaviour and security, followed by fixes and a repeat of every run.

| Check | Before | After |
|---|---|---|
| Automated suite on PostgreSQL | 446 passed | **488 passed** |
| Same on temporary SQLite (without the concurrency tests) | | 479 run; only the 8 expected differences failed |
| Request fuzzing, every non-admin URL, SQLite copy (about 165,000 requests) | 17 kinds of server error | not repeated |
| Request fuzzing on seeded PostgreSQL (about 100,000 requests) | 16 kinds, found midway through the fixes | **0 server errors** |
| Browser audit: 456 page loads, 4 widths, 4 kinds of user, axe 4.14 (WCAG 2.2 AA) | 13 rule types failing | 2 rule types: one inside the third-party text editor, one heading level fixed afterwards |
| Browser click-through at 390 and 1280 px | 2 broken controls and, later, a dead invoice button | 58 steps; the only messages are an intended refusal |
| Deployment check, migration drift, lint (`F,E9,B`) | Clean | Clean |
| `pip-audit` | 21 advisories, all in `pip` and `setuptools` | None |
| `bandit` (medium and high) | 1 high, 10 medium | 0 high; 1 medium false positive (a fixed web address) |

The 28 page failures the browser audit still lists are its own: a wrong sample address, a page
that does not exist, and five addresses that only accept form posts.

New tests are in `tests_platform/test_hardening.py`, including a sweep that calls every address as
a visitor, a shopper and a member and fails on a server error or an administrator page that
answers them. The browser and fuzzing scripts used temporary data and are not in the codebase.

Browsers other than Edge, real phones and assistive technology were not tried. No penetration
test was performed, and passing automated accessibility rules is not a WCAG conformance claim.

## Not tested

The browser scripts depended on local rehearsal data, were never part of the codebase and were
removed in the cleanup; a repeatable browser suite is still to be built.

* Razorpay against a test or live account
* A real Redis server
* Gunicorn, Nginx, systemd, TLS or anything on Linux
* Email delivery, SMS, Google sign-in, and the courier services
* Load, soak and availability targets
* Penetration test, or a clause by clause ASVS assessment
* Accessibility audit with assistive technology; browsers other than Edge (Chromium); real phones
* Restore time at production data volumes

## Profile pictures and demonstration mode

14 tests added (upload validation, replacement and removal deleting the old file, tree photos and name visibility, the seeder's refusals, and a small replay that must reconcile and restore the clock). The full suite is 502 tests, all passing on PostgreSQL 17. Pages were also checked by eye in a browser against a seeded demonstration database.
