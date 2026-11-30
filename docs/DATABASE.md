# Database

PostgreSQL only. The test suite was run on PostgreSQL 17. Money in the network apps is integer
paise (`bigint`); the older store tables keep `numeric(12,2)` rupees. Conversion happens only in
`core/money.py`. Floating point is never used for money.

## Network and money tables

| Table (model) | Holds | Important constraints |
|---|---|---|
| `Member` | One membership per account, member id `DL0000001` from a sequence | Unique member id, referral code, email, mobile; one root |
| `SponsorNode` | Who referred whom, materialised path `/1/8/31/` | One per member; set once |
| `BinaryPosition` | Placement: parent, side, path such as `LRL`, depth, child count | Unique `(parent, side)`; unique path; at most 2 children; depth equals path length |
| `PlacementHistory`, `MemberStatusHistory` | What changed, by whom, why | Append-only |
| `KycSubmission`, `BankAccount` | Identity and bank details, encrypted numbers | One live copy of a bank account per member |
| `CompensationPlan`, `PlanVersion` | Versioned rules | One active version; active needs a legal reference; rates at most 100% |
| `ReferralRule`, `RowRule` | Rates per level and category; row rewards | Locked by trigger once the version leaves draft or testing |
| `ProductCompensation` | Per product eligibility, business volume, points | |
| `OrderLineCompensation`, `OrderAttribution` | Snapshot taken when the order is created | One per line and per order |
| `CommissionRun` | One calculation per paid order and why levels were skipped | Unique order |
| `Commission`, `CommissionReversal` | Earnings and their reversals | One referral earning per order, beneficiary and level; reversed never exceeds amount |
| `BinaryAccount`, `BinaryVolumeEntry`, `BinaryAllocation`, `BinaryMatch` | Leg volume, its history, what each match consumed | Volume never negative; one match per member per cycle; entries append-only |
| `RowProgress`, `RowEvent`, `RowEntitlement` | Row completion and rewards | One granted reward per member and row across all versions |
| `LedgerAccount`, `JournalEntry`, `JournalLine` | Double entry cash ledger | Entries and lines append-only; each entry balances (deferred trigger); member balances never negative; unique idempotency key |
| `WalletAdjustment` | Manual corrections with requester and approver | Amount not zero |
| `TokenAccount`, `TokenEntry`, `TokenLot`, `TokenRedemption`, `TokenPolicy` | Separate token ledger with expiry lots | Balances never negative; entries append-only |
| `PayoutSettings`, `PayoutRequest`, `PayoutEvent`, `PayoutSettlement` | Withdrawals | Amount equals net plus fee plus tax; never both released and settled; unique bank reference; events append-only |
| `PaymentTransaction`, `RazorpayWebhookEvent`, `Refund`, `RefundLine` | Money in and out | Unique successful provider payment id; unique webhook event id; unique refund key |
| `OutboxEvent` | Pending consequences | Unique handler and dedupe key |
| `AuditLog` | Who did what | Append-only |

## Append-only and trigger protection

`core/db.py::append_only` adds a trigger rejecting `UPDATE` and `DELETE`. Other triggers keep
journal entries balanced and approved plan rules immutable. Corrections are new compensating
entries. A database superuser can still disable triggers: restrict production database roles.

## Locking

* Placement locks the parent position; the unique constraint backs it up.
* Ledger posting locks its accounts in primary key order, then reads balances.
* Withdrawals lock the member first, so one member's requests are serialised.
* Payment confirmation locks the transaction, then the order.
* Token operations lock the account.
* Connection settings: `statement_timeout` 30 s, `lock_timeout` 10 s.

## Sequences

`members_member_id_seq` and `orders_order_number_seq` (starts at 3000 or above the highest
existing number). Gaps are possible after a rolled back transaction.

## Migrations

All changes to existing store tables add columns, tables or constraints; no existing column or
table was dropped by the new migrations. `core.0027_rebrand` replaces the old brand name in site
settings and records the previous values in the audit log. `orders.0018` creates the order number
sequence and backfills payment state on existing orders.

Before any production migration:

```bash
python manage.py migrate --plan          # read it
python manage.py sqlmigrate <app> <name> # for anything unfamiliar
```

Take a backup first. Do not use `--fake`.

## Retention

Financial, audit and history rows are never deleted by the application. Data protection retention
periods for identity documents have not been decided; that is a legal input.
