# Compensation configuration

**Do not activate a plan without written legal advice.** India regulates direct selling and bans
money circulation and pyramid schemes; this software records an approval reference but cannot
judge whether a plan is lawful. The percentages (5, 4, 3, 2, 1), the joining bonus and the pair
amount are available as a ready-made draft (see below) and are never activated automatically.

## Where

Administrator portal, **Compensation**. Editing needs `compensation_manage` (NetworkAdmin or
SuperAdmin); approving, activating, suspending and retiring need `compensation_approve`
(SuperAdmin by default). Set `COMPENSATION_REQUIRE_SECOND_APPROVER=True` so the author cannot
approve their own version.

## Lifecycle

`draft → testing → awaiting approval → approved → active → suspended / retired`

* Only draft and testing versions can change. The database rejects changes to approved rules.
* To change a live plan choose **Copy into a new draft**, edit, approve and activate it. The
  previous version is retired automatically and keeps its history.
* Activation needs the legal approval reference. A first plan may be given a later start date.
  A replacement cannot: activating retires the current version at once, so activate it at the
  moment it should take over.

## Products first

**Compensation → Product eligibility.** Every product earns referral commission on its whole selling
price unless it is switched off here. Binary volume and personal volume points need a settings
record. For each product you can set:

| Setting | Meaning |
|---|---|
| Referral eligible (on by default), commissionable share | Which part of the selling price pays referral commission. Switch off to exclude a product |
| Binary eligible, business volume | Volume per unit added to legs |
| Personal volume points | Points toward activation and sales criteria |
| Token redeemable | Tokens may be used on this product |

Changes apply to orders created afterwards.

## Plan settings

Percentages in these settings are in **basis points** (100 = 1%). Money settings are in **paise**
(100 = ₹1).

| Setting | Default | Notes |
|---|---|---|
| Commission holding days | 0 | Earnings stay pending this long (a monthly plan ignores it and pays on the 1st) |
| Activation minimum points | 0 | 0 means staff activate manually |
| Placement strategy | balanced | or outer |
| Referral enabled | off | |
| Referral on repurchases only | off | On: nothing is paid on a member's first (activating) purchase; later orders pay |
| Referral earnings are paid | after holding days | Or monthly: exactly on the 1st of the next month, whatever the holding days |
| Referral requirement, minimum points | activated, 0 | Who may receive |
| Unqualified rule | skip | or compress to the next qualified sponsor |
| Referral ceiling | 0 | Required; level rates may not add up above it |
| Referral cap per sponsor per order | 0 | 0 means none |
| Retail referrer is level one | on | |
| Binary enabled, rate | off, 0 | Rate on the matched weak side |
| Left and right ratio | 1 : 1 | |
| Matching step | 100 | Whole steps only |
| Cycle | daily | or weekly |
| Carry forward | on | Off expires unmatched volume each cycle |
| Cap per member per cycle, cap flushes volume | 0, off | Off keeps the excess volume |
| Binary requirement, direct referral on each leg | activated, on | |
| Rows enabled, reversal policy | off, reverse | or keep granted rewards |
| Joining bonus enabled, amount, sponsor needs | off, 0, activated | Flat amount in paise, paid at once |
| Pair income enabled, amount per pair, weekly cap, member needs | off, 0, 0 (no limit), activated | Paid each Monday |

## The income plan: joining bonus, pair income and repurchase commission

`python manage.py create_income_plan <staff username>` creates the agreed plan as a **draft**:

| Income | Rule | Paid |
|---|---|---|
| Joining bonus | ₹100 to the sponsor when a member they referred is activated by a purchase | At once, to the available balance |
| Pair income | ₹100 for each pair, up to 50 pairs per member each Monday; the rest carry over | Every Monday |
| Repurchase referral | 5, 4, 3, 2, 1% of the purchase price (after discount, without delivery) for levels 1 to 5, from the buyer's second purchase | On the 1st of the next month |

**Activation.** A member who registers through a referral is *not activated*. Their first paid
order of at least the **minimum purchase** activates them (**Settings → Member activation**,
default ₹1,000; 0 means staff activate by hand). The amount is the merchandise value of one order
after coupons and tokens, without delivery. Orders below it do not count, and smaller orders are not
added together. The activating order pays the joining bonus. Repurchase commission is paid from the
member's second paid order onwards, counted by orders, not by activation: a ₹500 first order does not
activate, but the second order is already a repurchase. **Settings → Member activation** also holds
the **minimum purchase for repurchase commission** (default 0 = none); smaller repeat orders earn
their upline nothing. Every product qualifies unless its switch is turned off.

**Pairs.** A member's *row n* is the positions exactly n levels below them. One activated person on
the left and one on the right **in the same row** make a pair. People in different rows, people who
have not been activated by a purchase, and people on the same side do not pair. There is no time
limit. A member activated by staff without a purchase does not count in the rows and earns no joining
bonus for their sponsor.

* Pairs completed before a Monday (00:00, Indian time) are paid that Monday. The task runs daily at
  00:20; a repeat in the same week pays nothing more, so a missed run is repaired the next day.
* A member who does not qualify when the Monday arrives (not activated, or not in good standing) is
  not paid; the pairs wait and are paid on the first Monday they qualify, still within the weekly cap.
* Pairs that form while no plan pays pairs are counted but **never paid**, even after a plan starts.
* **Admin → Compensation → Earnings → Pay this week's pairs now** runs the same job by hand.


**Refunds.** None of this income is reversed. All sales are final, and a refund for a payment error
changes no earnings.

**Placement corrections.** Moving a branch recounts the rows above it. It is refused when pairs
above that branch have already been paid.

**Before pairs go live on an existing network:** migration `compensation.0006` counts everyone
already activated, so rows are right from day one; nothing is paid for those older pairs.
`manage reconcile` compares the stored row counters with the placement tree.

## Referral rates

One line per rule: `level, percent[, category slug]`.

```
1, 5
2, 3
3, 2
1, 8, accessories
```

Levels start at 1 without gaps, up to 20. A category line overrides the general rate for that
category.

## Row rules

One line per row: `row, criterion, reward type, reward, needs, minimum points`, optionally
followed by `token expiry days, reward from date, reward until date` (dates `YYYY-MM-DD`, both
inclusive; leave a field empty to skip it).

```
1, activated, cash, 250, activated, 0
2, verified, token, 100, kyc_verified, 0, 365
3, sales, cash, 500, activated, 500, , 2027-01-01, 2027-12-31
```

The number of positions a row needs is always 2ⁿ and is not configurable.

* Criteria: `occupied`, `registered`, `verified`, `activated`, `sales` (needs minimum points).
* Reward: `none`, `cash` (rupees), `token` (whole number). A reward is refused for `occupied` and
  `registered` rows.
* Needs (the beneficiary): `active`, `activated`, `kyc_verified`.
* Row *n* needs 2ⁿ qualifying positions: row 10 is 1,024 people, row 20 is over a million.

## Before activating

1. Check every number against the legally approved document.
2. In a staging copy, activate the version, place test orders, run **Release earnings that are
   due** and **Run binary matching now**, and check the figures.
3. Run `python manage.py reconcile`.
4. Estimate the worst case payout as a share of sales (referral ceiling plus binary rate plus
   rewards) and confirm the business can carry it. The platform does not enforce a company-wide
   payout ceiling across the three earning types.

## Suspending

**Suspend** stops new earnings immediately. Earnings already created keep their lifecycle. Orders
paid while no version is active are not recalculated later.
