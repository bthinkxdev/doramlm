# Compensation configuration

**Do not activate a plan without written legal advice.** India regulates direct selling and bans
money circulation and pyramid schemes; this software records an approval reference but cannot
judge whether a plan is lawful. Referral percentages in the original requirement (5, 4, 3, 2, 1)
are a proposal and are not preloaded.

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

**Compensation → Product eligibility.** A product without settings earns nothing. For each:

| Setting | Meaning |
|---|---|
| Referral eligible, commissionable share | Which part of the selling price pays referral commission |
| Binary eligible, business volume | Volume per unit added to legs |
| Personal volume points | Points toward activation and sales criteria |
| Token redeemable | Tokens may be used on this product |

Changes apply to orders created afterwards.

## Plan settings

Percentages in these settings are in **basis points** (100 = 1%). Money settings are in **paise**
(100 = ₹1).

| Setting | Default | Notes |
|---|---|---|
| Commission holding days | 7 | Cover your return and refund window |
| Activation minimum points | 0 | 0 means staff activate manually |
| Placement strategy | balanced | or outer |
| Referral enabled | off | |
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
   due** and **Run binary matching now**, refund an order, and check the figures.
3. Run `python manage.py reconcile`.
4. Estimate the worst case payout as a share of sales (referral ceiling plus binary rate plus
   rewards) and confirm the business can carry it. The platform does not enforce a company-wide
   payout ceiling across the three earning types.

## Suspending

**Suspend** stops new earnings immediately. Earnings already created keep their lifecycle. Orders
paid while no version is active are not recalculated later.
