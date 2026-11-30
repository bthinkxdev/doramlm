# Architecture

## Shape

One Django application (a modular monolith) backed by PostgreSQL, with Redis for caching, rate
limits and the Celery queue.

```
Browser ── Nginx ── Gunicorn (Django) ── PostgreSQL   (the only source of financial truth)
                         │
                         ├── Redis ── Celery worker ── email, couriers, outbox events
                         │              Celery beat   (schedule)
                         └── Razorpay API (server to server)
Razorpay ── signed webhook ──> /payments/webhooks/razorpay/
```

## Layers

| Layer | Where | Rule |
|---|---|---|
| Presentation | `views.py`, `portal/`, `dashboard/`, `api/`, templates | Parse input, check permission, call a service. No business rules. |
| Services | `*/services.py` | All writes. Transactions, row locks, validation, audit. |
| Selectors | `*/selectors.py` | Read queries. |
| Data | `models.py`, migrations | Constraints and triggers that hold even if application code is wrong. |

## Dependency direction

`core`, `audit`, `events` depend on nothing in the business apps. `ledger` and `tokens` know
members but nothing about orders or commissions. `compensation` calls `ledger`, `tokens` and
`network`. Commerce apps never call compensation directly for money: they publish events.

## Events and background work

Business changes that must have consequences publish an event **inside the same database
transaction** (`events.services.publish`). One row per subscriber is stored in `OutboxEvent`.
After commit the event id is queued; a sweep every 30 seconds picks up anything not queued.

* Each handler runs in a transaction with its own "done" marker, so database effects happen once.
* Failures retry with growing delays, up to 8 attempts, then become "dead" and are listed under
  Administrator portal, Background work.
* A unique `(handler, dedupe_key)` pair stops an event being recorded twice.

| Event | Consequence |
|---|---|
| `order.paid` | Referral commission, binary volume, personal volume |
| `order.refunded`, `order.cancelled` | Compensating entries |
| `member.placed`, `member.moved`, `member.eligibility_changed` | Row qualification is re-evaluated |
| `member.registered` | Welcome notice, email verification |
| `commission.credited`, `payout.status_changed`, `row.completed`, `security.bank_account_added` | Notices and email |

Best-effort follow-ups that may be lost (for example a status email from the older code) use
`core.queueing.enqueue_after_commit`: queued after commit, a broker failure is only logged.

## Scheduled jobs

Defined in `config/settings/base.py` (`CELERY_BEAT_SCHEDULE`), India time.

| When | Job |
|---|---|
| 30 s | Outbox sweep |
| 60 s | Release expired stock reservations; worker heartbeat |
| 15 min | Release commissions whose holding period ended; check pending Razorpay payments and refunds |
| 1 h | Cancel day-old unpaid orders that hold tokens; abandoned carts; India Post tracking |
| 00:10 to 00:45 | Daily reports, recurring schedules, sitemap |
| 01:00 | Binary matching |
| 01:30 | Token expiry |
| 02:00 | Ledger, token and withdrawal reconciliation (problems are logged as CRITICAL) |

## What happens when a dependency fails

| Failure | Behaviour |
|---|---|
| Redis unreachable | Content cache lookups are misses, so pages are served from the database. Orders can be placed and payments recorded; their follow-up work waits in the outbox and runs after recovery. Sign-in and rate-limited actions fail rather than run without limits. Queueing adds up to about a second per queued task when Redis does not answer. |
| Worker stopped | Work accumulates in the outbox. `/health/ready/` reports `background_worker: not_seen`. |
| Razorpay unreachable | Starting an online payment fails with a message. An uncertain return is left pending and settled by webhook or the 15 minute check. |
| Email failing | The outbox retries; the business change is unaffected. |
| PostgreSQL unreachable | The application is unavailable; `/health/ready/` returns 503. |

## Security

| Control | Implementation |
|---|---|
| Staff sign-in | Password only (two-step verification was removed on the owner's instruction), throttled per account and address; 8 hour sessions that can be revoked. |
| Roles | `dashboard/permissions.py`: six roles over named permissions, checked in every administrative view and API; denials are audited. |
| Member privacy | A member can open only their own binary subtree and sponsor team. Team views show first name and initial, never contact or money data. |
| Content Security Policy | Per request script nonce; no inline handlers. The Django admin (`/admin/`) still allows inline scripts. |
| Secrets | Environment only. Bank account and identity numbers are encrypted (Fernet, rotatable keys). |
| Uploads | Identity documents and payout proofs are checked by content, stored outside the public media folder and served only through permission-checked views. |
| Throttling | Sign-in: 8 failures per 15 minutes. API: 60 per minute anonymous, 240 signed in, 20 for sensitive actions. Nginx adds a limit on sign-in paths. |
| Sessions | Listed and revocable by the user; staff sessions expire after 8 hours. |
| Audit | Append-only `AuditLog` with actor, before, after, reason, address and request id; secrets are redacted. |

Third-party browser libraries kept from the earlier store and loaded from public CDNs without
subresource integrity: Tabler icons and ApexCharts (administrator portal), TinyMCE (size
charts), Tom Select (checkout state list), html2pdf (invoices). None is a front-end framework.

## Front end

Django templates, CSS tokens in `static/ui/css/tokens.css`, and small vanilla JavaScript modules:

| File | Purpose |
|---|---|
| `static/ui/js/partials.js` | Partial page updates from `hx-*` attributes using `fetch` |
| `static/ui/js/widgets.js` | Modals, side panels, dropdowns, carousel, toasts |
| `static/ui/js/actions.js` | Declarative confirm, copy, auto submit; double-submit guard |
| `static/ui/js/forms.js` | API forms with server confirmed success |
| `static/ui/js/modules/binary-tree.js` | Tree view, at most 4 rows per request |
