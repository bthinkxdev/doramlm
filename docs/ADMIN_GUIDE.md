# Administrator guide

Open the site's address: it shows the sign-in page, then your dashboard. Staff sign in with a
password only, so use a long one that is used nowhere else. After repeated wrong passwords sign-in
pauses for 15 minutes. The Django admin (`/admin/`) uses the same sign-in page.

The dashboard shows the network figures, the work waiting for you and shortcuts. Everything about
selling (orders, products, customers, marketing, shop pages, reports) is inside **Online store** in
the menu; **Visit store** shows the shop as buyers see it.

The menu shows only what your role allows. Every change is recorded in the audit trail.

## Roles

| Role | Can |
|---|---|
| SuperAdmin | Everything, including approving compensation plans and managing staff |
| StoreAdmin | Catalogue, content, marketing, orders, returns, refunds, customers, reports, settings, support |
| FinanceAdmin | Payments, refunds, reports, wallets and adjustments, withdrawals and settlement, audit, background work |
| ComplianceOfficer | Members (view), identity and bank checks, plans and wallets (view), audit |
| NetworkAdmin | Members, placement corrections, drafting compensation plans |
| SupportAgent | Members and customers (view), support requests and announcements |

Give each person the smallest role that works, and separate who approves money from who sends it.

## First setup

1. **Settings:** project name, member ID prefix, logo, contact details, delivery charge. A new
   name appears everywhere at once; a new prefix applies to members registered afterwards.
   Fill in **Business details and grievance officer**: Indian e-commerce and direct selling rules
   require them to be shown, and the Contact page shows them once entered.
   If Django admin → Site settings → the action *Remove the old payment keys stored in the
   database* is available to you, run it once after the new keys are in the environment.
2. Replace banners, pages and policies that carry old wording; have policies reviewed.
3. **Staff and roles:** create accounts.
4. **Compensation → Product eligibility,** then draft the plan. See
   [compensation configuration](COMPENSATION_CONFIGURATION.md).
5. **Withdrawals → Withdrawal settings:** minimum, maximum, fee, tax rate (confirm with your
   accountant), identity and email requirements. Off until you enable it.
6. **Wallets and ledger → Token policy:** off until you enable it.

## Running the shop

The shop is laid out like a grocery app for household goods.

| To change | Where |
|---|---|
| A category's icon | **Online store → Categories** → *Shop icon*. Left blank, one is chosen from the name. |
| The pack size under a product name | Product → *Pack size* (`1 L`, `500 g`, `Pack of 3`) |
| Several packs of one product | Add each as a variant of type `packaging`; buyers pick one when they press ADD |
| The percentage "OFF" badge and **Offers** row | Set the selling price below the MRP |
| Country of origin and manufacturer on a product page | Product → *Country of origin*, *Manufacturer, packer or importer* |
| Banners | **Online store → Banners**. 1600 x 600 pixels fills the space; other shapes are fitted without cropping |

## Daily work

| Task | Where and how |
|---|---|
| Check the business | **Business overview** |
| Register or find a member | **Members**. **Register a member** (top right) opens a form: type the referral code and the vacant positions in that member's team are listed to choose from (search by name or ID). |
| Activate, suspend, adjust a wallet, correct placement | Member page; each needs a reason |
| View the network | **Binary tree** |
| Verify identity and bank accounts | **Identity checks**. Open the document, then approve or reject with a reason. You cannot review your own. |
| Orders | **Orders**: confirm, mark ready to ship, tracking. India Post is the courier; later stages come from its updates. |
| Money on an order | Order → **Payments and refunds**. Investigate anything flagged "needs refund". |
| Cash on delivery | After delivery: **Record cash collected on delivery** with the remittance reference |
| Returns | **Returns** |
| Earnings | **Compensation → Earnings**; release due earnings or run matching manually if needed |
| Support | **Support**: reply, or send an announcement |
| Reviews | **Online store → Reviews**. Only buyers whose order was delivered can write one, once per product |
| Reports | The screen covers at most 366 days at a time; the export follows the dates you choose |

## Paying a withdrawal

1. **Withdrawals**, open the request. Check the member's standing, identity and bank verification.
2. **Start review**, then **Approve**, then **Mark processing**. Full account numbers appear only
   during these stages, and viewing them is recorded.
3. Transfer the **amount to transfer** (after fee and tax) from the company bank.
4. **Record the bank settlement:** method, UTR, date and proof file. Only now is it "Paid". This
   cannot be undone.

**Bank transfer failed** returns it to approved with the money still reserved. **Put on hold**
keeps it reserved. **Reject** returns the money to the member's wallet. For a batch, filter the
list by "processing" and **Export CSV** (account numbers are included only for staff allowed to
settle; treat the file as sensitive and delete it after use).

## Wallet adjustments

Used for genuine corrections only. Amount, reason, and a second administrator above the configured
threshold. Past entries are never edited.

## Checks to make

| How often | Check |
|---|---|
| Daily | **Background work** has no dead items; payments needing refund; withdrawal queue |
| Weekly | **Wallets and ledger → Reconciliation** shows no problems |
| Monthly | Staff list and roles; a restore check; audit trail for unusual adjustments or placement moves |

If reconciliation reports a problem, stop paying withdrawals and have a developer investigate. Do
not edit the database.
