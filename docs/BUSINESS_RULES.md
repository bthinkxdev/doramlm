# Business rules

How the platform behaves. Every rate, limit and reward is configuration
([COMPENSATION_CONFIGURATION.md](COMPENSATION_CONFIGURATION.md)); nothing is earned until an
approved plan version is active.

## Membership

* Registration needs an active sponsor's referral code or member id and acceptance of the member
  agreement. Email and Indian mobile number must be unique among members.
* Buying never creates a membership. A signed-in shopper may choose to join. Staff accounts cannot
  join, except the Super Admin as the single root member.
* **Activated** is set by an administrator, or automatically when personal volume reaches the
  plan's threshold. **Status** (active, suspended, terminated and so on) needs a recorded reason.
  A terminated membership cannot be reopened.
* Identity documents are reviewed by staff, never by the member concerned. Only the last four
  digits of an Aadhaar number are stored.

## Two separate trees

* **Sponsor tree:** who referred whom. Fixed at registration. Used for referral commission.
* **Binary tree:** where a member is placed, left or right, at most two children. Used for binary
  volume and rows. Automatic placement fills the shallowest open position in the sponsor's team
  ("balanced") or follows one outer edge, and may prefer a leg. A specific position may be
  requested only inside the sponsor's own team.
* Staff can correct a placement (the member and everyone below) with a reason. A move is refused if
  it would create a loop, use an occupied position, or if business volume has already been booked
  from the branch. Row qualification is re-checked for both the old and the new upline.

## What an order is worth

Taken when the order is created and never recalculated if products change:

* A signed-in member's purchase counts as their own. Otherwise an active referrer remembered from
  a referral link is credited. A suspended member earns nothing from their own purchase.
* Each line records commissionable amount, business volume and personal volume points, **after**
  coupon and token discounts. Delivery charges earn nothing. Products without compensation settings
  earn nothing.

## When earnings are calculated

Only after money is confirmed: a verified online payment, or cash on delivery recorded by staff
after the order is delivered. Each order is calculated once, under the version active at that
moment. If none is active it earns nothing, permanently.

## Referral commission

* Level 1 is the buyer's sponsor (or, for a retail sale, the referring member when the plan says
  so), then upward.
* A level is paid only to an eligible member. Unqualified members are skipped or compressed past,
  as configured; the reason is recorded.
* Rates may differ by category. Amounts are rounded down. A ceiling on all levels together and an
  optional cap per sponsor per order apply.

## Binary matching

* A paid order adds its business volume to the correct leg of every placement ancestor.
* Once per cycle (daily or weekly) an eligible member's two legs are matched in the configured
  ratio and step; commission is the rate applied to the matched weak side, up to the cap.
  Optionally an activated direct referral is required on each leg.
* Oldest volume is used first. Unmatched volume carries forward or expires, as configured.

## Rows

Row *n* of a member is the 2ⁿ positions exactly *n* levels below. It completes only when **all**
of them meet the criterion. A reward is paid once per member and row, across all plan versions.
Rewards for mere sign-ups are not allowed by plan validation: a rewarded row must require
activation, identity verification or sales.

## Earnings lifecycle

`pending` for the holding period, then `released` to the available wallet. A suspended member's
earnings stay pending. Staff can run release and matching manually; both are safe to repeat.

## Refunds and cancellations

Only a **processed** refund or the cancellation of a paid order changes anything:

* Referral commission is reversed in proportion to the refunded commissionable amount (exact lines
  for item refunds).
* Binary volume is removed; matches that used it are undone proportionally and their commission
  reversed.
* Personal volume is reduced; rows are re-evaluated and rewards kept or reversed per plan.
* Redeemed tokens return in proportion.
* If money already left the wallet, the shortfall is recorded as **recoverable** and taken from the
  next released earnings. The wallet never goes negative.

## Cash wallet

Pending, available, reserved (for withdrawals) and recoverable balances, all from the ledger.
Manual adjustments need a reason; above configured thresholds a second administrator must
approve. Nobody can adjust their own wallet.

## Tokens

Promotional units, not money: no transfer between members and no cash conversion. Redemption is
off until enabled, applies only to eligible products, up to a share of the eligible amount, and
always leaves a minimum amount payable in money. Tokens are reserved at checkout, redeemed on
payment, released if the order closes unpaid, and may expire.

## Withdrawals

```
requested → under review → approved → processing → paid
     │            │            │           └──> approved (bank transfer failed)
     └─ cancelled (member)     └─ on hold / rejected (money returns to the wallet)
```

* Needs withdrawals to be enabled, an active member, an approved bank account and, unless
  configured otherwise, verified email and identity.
* The amount is reserved when requested. Bank details, fee and tax are copied onto the request.
* Nothing is sent automatically. "Paid" needs the bank reference (unique), date and proof file.
* Staff cannot process their own withdrawal. Optionally the approver and the person recording
  payment must differ.

## Orders and stock

Online orders reserve stock for 15 minutes; cash on delivery takes it at once. Delivery stages
from "picked up" onward are set only by courier updates.
