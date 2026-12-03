# Business rules

How the platform behaves. Every rate, limit and reward is configuration
([COMPENSATION_CONFIGURATION.md](COMPENSATION_CONFIGURATION.md)); nothing is earned until an
approved plan version is active.

## Membership

* Registration needs an active sponsor's referral code or member id and acceptance of the member
  agreement. Email and Indian mobile number must be unique among members.
* Buying never creates a membership. A signed-in shopper may choose to join. Staff accounts cannot
  join, except the Super Admin as the single root member.
* **Activated** is set by an administrator, automatically by the member's first paid order of at
  least the shop's minimum purchase (Settings, default ₹1,000: merchandise after discounts, delivery
  excluded, one order, never added together), or when personal volume reaches the plan's threshold.
  Until then a member is registered but inactive: they earn nothing and do not count in anyone's
  pairs. Activation never needs a compensation plan; the incomes below do. **Status** (active, suspended, terminated and so on) needs a recorded reason.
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

## Joining bonus

When a member's first qualifying order activates them, their sponsor receives the plan's flat
bonus, available at once. It is paid once per referred member, only to a sponsor who qualifies at
that moment, and not at all for staff activation. Income is final: it is never reversed.

## Repurchase referral commission

A plan can restrict referral commission to **repurchases**: the member's second and later paid
orders. It is the order of purchases that counts, not activation, so a first order below the
activation minimum is still a first purchase and the order after it is a repurchase. Orders since
cancelled or fully refunded do not count as an earlier purchase (a payment error can still be refunded). Retail customers are not members,
so their orders earn nothing under this rule. The percentage depends on how many sponsor levels the
buyer is below the earner (level 1 nearest). By default every product qualifies (a per-product
switch turns one off), and an optional minimum order value for repurchases is set in the shop
settings (0 = none). A plan may settle it on exactly the 1st of the next month; holding days then
do not apply.

## Pair income

Row *n* of a member is the positions exactly *n* levels below them. An activated person on the left
and an activated person on the right in the **same row** make a pair; the pairs of a row are the
smaller of the two counts, and a member's pairs are the sum over rows. Only members activated by a
qualifying purchase count; one activated by staff without a purchase does not. There is no time limit. Each
Monday a qualifying member is paid the plan's amount for every pair completed before that Monday,
up to the weekly cap; the rest carry over. Pairs formed while no plan paid pairs are never paid.
Pairs are final: refunding or cancelling the order that activated a member does not cancel them.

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


## No returns, no refunds, income is final

All sales are final: the shop has no customer returns, replacements, refunds or cancellations of
paid orders (the policy pages say so). Joining, pair, repurchase and every other earning is final once
earned and is never reversed because of a refund or cancellation. The only refunds are for payment
errors, such as a duplicate charge or money taken for an order that was not confirmed; staff issue
them from the order's **Payments and refunds** screen, and they change no earnings. A refund can never
exceed the money captured.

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
