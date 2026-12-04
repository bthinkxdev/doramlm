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
| StoreAdmin | Catalogue, content, marketing, orders, refunds for payment errors, customers, reports, settings, support |
| FinanceAdmin | Payments, refunds, reports, wallets and adjustments, withdrawals and settlement, audit (including export), background work |
| ComplianceOfficer | Members (view), identity and bank checks, plans and wallets (view), audit (including export) |
| NetworkAdmin | Members (including editing profiles and photos), placement corrections, drafting compensation plans |
| SupportAgent | Members and customers (view), support requests and announcements |

Give each person the smallest role that works, and separate who approves money from who sends it.

## First setup

1. **Settings:** project name, member ID prefix, logo, contact details, delivery charge, and the
   **minimum purchase that activates a member** (default ₹1,000). A new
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

Every action that asks for something is a button at the top of its page (or under the table it belongs to). It opens a pop-up with the fields; nothing is edited in the page itself. Settings pages show what is set now, with an **Edit** button.

| Task | Where and how |
|---|---|
| Check the business | **Business overview** |
| Register or find a member | **Members**. **Register a member** (top right) opens a form that starts with your own referral code (change it to register under someone else) and lists the vacant positions in that member's team to choose from (search by name or ID). Members are registered here, not in `/admin/`, so placement and referral rules always apply. |
| Activate, suspend, adjust a wallet, correct placement | Member page; each needs a reason |
| Correct a member's name, email, mobile, username or photo | Member page → **Edit profile** / **Change photo** (needs the *members_edit* permission). A changed email or mobile must be verified again. Money records cannot be changed here. |
| Change a member's ID or referral code (development and demonstration sites only) | Member page → **Change ID and referral code** (*members_edit*). 4–16 letters or digits, not used by anyone else as an ID or a code. Links and codes already shared stop working. |
| Change who referred a member (development and demonstration sites only) | Member page → **Change sponsor** (*network_manage*). The member and everyone they referred move together; the binary placement does not. Income already paid is never taken back; the joining bonus is paid once per member, so it is not paid again. Not possible for the first member, or to someone in the member's own team. |
| See who changed an ID, code or sponsor | Member page → **Status history** (old and new value, reason, who) and **Change and access history** (the hash-chained audit log: `member.identifiers_changed`, `member.sponsor_changed`). Both need a reason and neither can be edited or removed. On a production site these changes are refused. |
| Edit store, shop, customer or settings data | The same screens as before; **every edit and every delete now asks for a reason** |
| See anyone's referrals and what they earned | **Referrals**. It opens on the first member (the top of the network). Tabs: **All**, then levels 1 to 5, each with the person's photo, full name, level, activation and what they have earned the member being viewed. Click a name to open that person's referrals, or type any member ID or referral code. |
| View the network | **Binary tree**: up to 7 levels fitted to the screen, with photos; type a member ID to start from anyone |
| Verify identity and bank accounts | **Identity checks**. Open the document, then approve or reject with a reason. You cannot review your own. |
| Orders | **Orders**: confirm, mark ready to ship, tracking. India Post is the courier; later stages come from its updates. |
| Money on an order | Order → **Payments and refunds**. Investigate anything flagged "needs refund". |
| Cash on delivery | After delivery: **Record cash collected on delivery** with the remittance reference |
| Returns | None. All sales are final; there is no returns screen. Refunds are only for payment errors. |
| Earnings | **Compensation → Earnings**; release due earnings, run matching or pay this week's pairs manually if needed |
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

## Strict records: what is logged and why

Everything an administrator does leaves an entry in **Audit trail** that nobody can edit or remove.

* **Every change** is saved with who, when, from which address, what it was before and after, and the
  reason given. Edits and deletes of store data, customers, orders (delivery address), members and settings
  cannot be saved without a reason. Passwords, keys and tokens are never written to it.
* **Every write is caught.** If any admin screen ever saves something without writing its own entry, a
  generic `admin.write` entry is added automatically, so no action is unattributed.
* **Opening sensitive records is logged too** (`data.viewed`): a member's page, a customer, an order, a
  withdrawal, the wallet overview, and identity documents. Use this to answer "who looked at this?".
* **Each member's page has "Change and access history"** (for roles with audit access).
* **Tamper check.** Each entry holds a fingerprint of itself and of the entry before it. The Audit trail
  page shows **Tamper check: Intact** for the latest entries; run `python manage.py verify_audit_chain` for
  all of them. Any changed, removed or inserted entry is reported. Entries made before this was switched on
  are not fingerprinted.
* **Exporting** the audit trail needs the *audit_export* permission and is itself logged.
* **Money is corrected, never edited.** Wallet balances, the ledger, commissions and withdrawal history
  cannot be edited by anyone. To correct money, post an adjustment (a new entry that cancels or fixes the
  old one, with a reason and, where set, a second approval).

## Checks to make

| How often | Check |
|---|---|
| Daily | **Background work** has no dead items; payments needing refund; withdrawal queue |
| Weekly | **Wallets and ledger → Reconciliation** shows no problems |
| Monthly | Staff list and roles; a restore check; audit trail for unusual adjustments or placement moves; run `verify_audit_chain` and confirm it verifies |

If reconciliation reports a problem, stop paying withdrawals and have a developer investigate. Do
not edit the database.
