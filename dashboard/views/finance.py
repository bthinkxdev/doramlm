"""Wallets, ledger, withdrawals, refunds and reconciliation."""

from __future__ import annotations

import secrets
from decimal import Decimal

from django import forms
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from audit import services as audit
from core.crypto import decrypt
from core.csv_export import csv_response
from core.money import MONEY_DIGITS, MAX_UNITS, format_inr, from_paise, to_paise
from core.uploads import CONTENT_TYPES
from dashboard.access import has_admin_perm, require_admin
from dashboard.ops import (
    Action,
    ActionForm,
    Cell,
    button,
    cleaned,
    details,
    link,
    member_cell,
    page,
    paginate,
    run,
    summary,
    table,
)
from ledger import adjustments
from ledger import selectors as ledger_selectors
from ledger.models import JournalEntry, LedgerAccount, WalletAdjustment
from orders.models import Order
from payments import refunds
from payments import services as payments
from payments.models import PaymentStatus, Refund
from payouts import services as payouts
from payouts.models import PayoutRequest, PayoutSettings, SettlementMethod
from tokens import services as tokens
from tokens.models import TokenEntry
from tokens.selectors import liability_units, reconcile as reconcile_tokens

_TONE = {"paid": "ok", "applied": "ok", "processed": "ok", "rejected": "bad", "cancelled": "bad", "failed": "bad"}


def _pill(value, label):
    return Cell(label, tone=_TONE.get(value, "wait"))


class LedgerFilter(ActionForm):
    member = forms.CharField(required=False, label="Member ID")


@require_admin("wallets_view", log_read="ledger.wallets")
@require_GET
def wallets(request):
    form = LedgerFilter(request.GET or None)
    entries = JournalEntry.objects.select_related("member").prefetch_related("lines__account")
    token_entries = TokenEntry.objects.select_related("account__member")
    if form.is_valid() and form.cleaned_data["member"]:
        member_id = form.cleaned_data["member"].strip()
        entries = entries.filter(member__member_id__iexact=member_id)
        token_entries = token_entries.filter(account__member__member_id__iexact=member_id)
    page_obj = paginate(request, entries)
    owed = ledger_selectors.liabilities()
    waiting = WalletAdjustment.objects.filter(status="requested").select_related("member", "requested_by")
    blocks = []
    if waiting:
        decisions = []
        if has_admin_perm(request.user, "wallets_adjust"):
            for item in waiting[:10]:
                url = reverse("dashboard:adjustment-decide", args=[item.pk])
                decisions.append(button(f"Approve #{item.pk}", url, hidden={"decision": "approve"}, confirm="Apply this adjustment?", style="primary"))
                decisions.append(button(f"Reject #{item.pk}", url, hidden={"decision": "reject"}, confirm="Reject this adjustment?"))
        blocks.append(table("Adjustments awaiting a second approval", ["Requested by", "Member", "Wallet", "Amount", "Reason"], [
            [a.requested_by, member_cell(a.member), a.wallet, format_inr(a.amount) if a.wallet == "cash" else a.amount, a.reason] for a in waiting
        ], actions=decisions))
    blocks += [
        table("Cash journal", ["When", "Type", "Member", "Lines", "Amount", "Description"], [
            [e.created_at, e.get_entry_type_display(), member_cell(e.member) if e.member else None,
             "\n".join(f"{'Dr' if line.direction == 'D' else 'Cr'} {line.account.get_kind_display()} {format_inr(line.amount_paise)}" for line in e.lines.all()),
             format_inr(e.amount_paise), e.description] for e in page_obj.object_list
        ], page=page_obj, empty="No journal entries."),
        table("Latest token entries", ["When", "Member", "Type", "Available", "Reserved", "Description"], [
            [t.created_at, member_cell(t.account.member), t.get_entry_type_display(), t.available_delta, t.reserved_delta, t.description]
            for t in token_entries[:20]
        ], empty="No token entries."),
        table("System accounts", ["Account", "Balance"], [
            [a.get_kind_display(), format_inr(a.balance_paise)] for a in LedgerAccount.objects.filter(member__isnull=True)
        ]),
    ]
    return page(request, title="Wallets and ledger", section="wallets", filters=form, blocks=blocks,
                stats=[("Pending earnings owed", format_inr(owed["member_pending"])), ("Available wallets", format_inr(owed["member_available"])),
                       ("Reserved for withdrawals", format_inr(owed["member_reserved"])), ("Recoverable from members", format_inr(owed["member_recoverable"])),
                       ("Tokens outstanding", liability_units())],
                actions=[link("Reconciliation", "dashboard:reconciliation"), link("Token policy", "dashboard:token-policy")])


@require_admin("wallets_adjust")
@require_POST
def adjustment_decide(request, pk: int):
    item = get_object_or_404(WalletAdjustment, pk=pk)
    approve = request.POST.get("decision") == "approve"
    return run(request, lambda: adjustments.decide(item, approve=approve, actor=request.user, request=request).get_status_display(),
               "Adjustment: {result}.", back=reverse("dashboard:wallets"))


@require_admin("wallets_view")
@require_GET
def reconciliation(request):
    checks = [
        ("Cash ledger: entries balance and balances match", ledger_selectors.reconcile()),
        ("Token ledger: balances and lots match", reconcile_tokens()),
        ("Withdrawals: reservations match request states", payouts.reconcile()),
    ]
    paid_without_money = Order.objects.filter(paid_at__isnull=False, payment_transactions__isnull=True)
    from events.models import OutboxEvent

    checks.append(("Paid orders without a payment record created by this platform", [
        o.order_number for o in paid_without_money[:20]
    ]))
    checks.append(("Background events that failed permanently", [str(e) for e in OutboxEvent.objects.filter(status="dead")[:20]]))
    flagged = Order.objects.filter(payment_transactions__status=PaymentStatus.SUCCESS, payment_transactions__metadata__has_key="needs_refund").distinct()
    checks.append(("Payments received that need a refund", [
        Cell(o.order_number, url=reverse("dashboard:order-detail", args=[o.pk])) for o in flagged[:20]
    ]))
    blocks = [details("Results", [
        (name, Cell("Passed", tone="ok") if not problems else Cell(f"{len(problems)} item(s)", tone="bad")) for name, problems in checks
    ])]
    for name, problems in checks:
        if problems:
            blocks.append(table(name, ["Item"], [[p] for p in problems]))
    return page(request, title="Reconciliation", section="wallets", blocks=blocks, actions=[link("Wallets", "dashboard:wallets")],
                subtitle="Computed from the records each time this page is opened.")


class TokenPolicyForm(ActionForm):
    redemption_enabled = forms.BooleanField(required=False, label="Allow token redemption at checkout")
    token_value_rupees = forms.DecimalField(min_value=0, max_digits=9, decimal_places=2, label="Discount value of one token (₹)")
    max_share_percent = forms.DecimalField(min_value=0, max_value=100, decimal_places=2, label="Largest share of eligible items payable with tokens (%)")
    min_redemption_units = forms.IntegerField(min_value=1, max_value=MAX_UNITS, label="Minimum tokens per redemption")


@require_admin("wallets_view")
def token_policy(request):
    policy = tokens.get_policy()
    url = reverse("dashboard:token-policy")
    if request.method == "POST":
        if not has_admin_perm(request.user, "wallets_adjust"):
            raise PermissionDenied
        data, failure = cleaned(request, TokenPolicyForm, back=url)
        if failure:
            return failure

        def save():
            before = {"enabled": policy.redemption_enabled, "paise_per_token": policy.paise_per_token, "share_bps": policy.max_order_share_bps}
            policy.redemption_enabled = data["redemption_enabled"]
            policy.paise_per_token = to_paise(data["token_value_rupees"])
            policy.max_order_share_bps = int(data["max_share_percent"] * 100)
            policy.min_redemption_units = data["min_redemption_units"]
            policy.save()
            audit.record(action="tokens.policy_changed", entity=policy, before=before,
                         after={"enabled": policy.redemption_enabled, "paise_per_token": policy.paise_per_token, "share_bps": policy.max_order_share_bps}, request=request)

        return run(request, save, "Token policy saved.", back=url)
    form = TokenPolicyForm(initial={
        "redemption_enabled": policy.redemption_enabled, "token_value_rupees": from_paise(policy.paise_per_token),
        "max_share_percent": policy.max_order_share_bps / 100, "min_redemption_units": policy.min_redemption_units,
    })
    return page(request, title="Token policy", section="wallets", subtitle="Have the legal and accounting treatment of tokens confirmed before enabling redemption.",
                actions=[link("Wallets", "dashboard:wallets")], blocks=[summary("Redemption rules", form)],
                operations=[Action("Edit rules", url, "Save", form)] if has_admin_perm(request.user, "wallets_adjust") else ())


# --- withdrawals ---------------------------------------------------------------------------------
class PayoutFilter(ActionForm):
    status = forms.ChoiceField(required=False, choices=[("", "All")] + [(v, v.replace("_", " ").title()) for v in ("requested", "under_review", "approved", "processing", "on_hold", "paid", "rejected", "cancelled")])
    q = forms.CharField(required=False, label="Member ID or reference")


def _payout_queryset(request):
    form = PayoutFilter(request.GET or None)
    queryset = PayoutRequest.objects.select_related("member", "settlement")
    if form.is_valid():
        if form.cleaned_data["status"]:
            queryset = queryset.filter(status=form.cleaned_data["status"])
        query = form.cleaned_data["q"].strip()
        if query:
            queryset = queryset.filter(member__member_id__iexact=query) | queryset.filter(reference__iexact=query)
    return form, queryset


@require_admin("payouts_review")
@require_GET
def payout_list(request):
    form, queryset = _payout_queryset(request)
    page_obj = paginate(request, queryset)
    return page(request, title="Withdrawals", section="payouts", filters=form,
                actions=[link("Export CSV", "dashboard:payout-export", query=request.GET.urlencode()), link("Withdrawal settings", "dashboard:payout-settings")],
                blocks=[table("", ["Reference", "Requested", "Member", "Amount", "To pay", "Status", "UTR"], [
                    [Cell(p.reference, url=reverse("dashboard:payout-detail", args=[p.pk])), p.created_at, member_cell(p.member),
                     format_inr(p.amount_paise), format_inr(p.net_paise), _pill(p.status, p.get_status_display()),
                     getattr(getattr(p, "settlement", None), "utr", None)] for p in page_obj.object_list
                ], page=page_obj, empty="No withdrawal requests.")])


class NoteForm(ActionForm):
    note = forms.CharField(max_length=300, required=False, label="Note (required to hold, reject or report a bank failure)")


class SettleForm(ActionForm):
    method = forms.ChoiceField(choices=SettlementMethod.choices)
    utr = forms.CharField(max_length=40, label="UTR / bank reference")
    settled_on = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    proof = forms.FileField(label="Bank proof (PDF, PNG or JPEG)")


_BUTTONS = [("review", "Start review"), ("approve", "Approve"), ("process", "Mark processing"), ("hold", "Put on hold"),
            ("bank_failed", "Bank transfer failed"), ("reject", "Reject and return money")]


@require_admin("payouts_review", log_read="payouts.payoutrequest")
@require_GET
def payout_detail(request, pk: int):
    payout = get_object_or_404(PayoutRequest.objects.select_related("member", "bank_account", "approved_by"), pk=pk)
    url = reverse("dashboard:payout-action", args=[pk])
    settlement = getattr(payout, "settlement", None)
    show_account = payout.status in ("under_review", "approved", "processing")
    if show_account:
        audit.record(action="payout.account_number_viewed", entity=payout, request=request)
    account_number = decrypt(payout.account_encrypted) if show_account else f"····{payout.account_last4}"
    blocks = [
        details("Request", [
            ("Status", _pill(payout.status, payout.get_status_display())),
            ("Member", Cell(f"{payout.member.member_id} {payout.member.full_name}", url=reverse("dashboard:member-detail", args=[payout.member_id]))),
            ("Account standing", payout.member.get_status_display()), ("Identity", payout.member.get_kyc_status_display()),
            ("Amount", format_inr(payout.amount_paise)), ("Fee", format_inr(payout.fee_paise)), ("Tax withheld", format_inr(payout.tax_paise)),
            ("Amount to transfer", format_inr(payout.net_paise)), ("Approved by", payout.approved_by),
        ]),
        details("Beneficiary (as requested)", [("Holder", payout.holder_name), ("Bank", payout.bank_name), ("IFSC", payout.ifsc), ("Account number", account_number),
                                               ("Verification", payout.bank_account.get_status_display())]),
        table("History and notes", ["When", "From", "To", "By", "Note", "Visibility"], [
            [e.created_at, e.from_status, e.to_status, e.actor, e.note, "Internal" if e.internal else "Member"] for e in payout.events.select_related("actor")
        ]),
    ]
    if settlement:
        blocks.append(details("Settlement", [("Method", settlement.get_method_display()), ("UTR", settlement.utr), ("Date", settlement.settled_on),
                                             ("Recorded by", settlement.recorded_by), ("Proof", Cell("Download proof", url=reverse("dashboard:payout-proof", args=[pk])))]))
    actions = []
    available = [(a, label) for a, label in _BUTTONS if payout.status in payouts.ACTIONS[a][0]]
    for action, label in available:
        actions.append(Action(label, url, label, NoteForm(), {"action": action}, confirm=f"{label}?",
                              style="danger" if action == "reject" else "primary"))
    if payout.status == "processing" and has_admin_perm(request.user, "payouts_settle"):
        actions.insert(0, Action("Record the bank settlement", url, "Mark as paid", SettleForm(), {"action": "settle"},
                                 confirm="Confirm the money has left the company account?", help="This cannot be undone."))
    actions.append(Action("Add an internal note", url, "Save note", NoteForm(), {"action": "note"}))
    return page(request, title=f"Withdrawal {payout.reference}", section="payouts", blocks=blocks, operations=actions, actions=[link("All withdrawals", "dashboard:payout-list")])


@require_admin("payouts_review")
@require_POST
def payout_action(request, pk: int):
    back = reverse("dashboard:payout-detail", args=[pk])
    get_object_or_404(PayoutRequest, pk=pk)
    action = request.POST.get("action", "")
    if action == "settle":
        if not has_admin_perm(request.user, "payouts_settle"):
            audit.record(action="security.permission_denied", request=request, reason="payouts_settle")
            raise PermissionDenied
        data, failure = cleaned(request, SettleForm, back=back)
        return failure or run(request, lambda: payouts.settle(pk, actor=request.user, request=request, **data), "Marked as paid.", back=back)
    data, failure = cleaned(request, NoteForm, back=back)
    if failure:
        return failure
    if action == "note":
        return run(request, lambda: payouts.add_note(pk, actor=request.user, note=data["note"]), "Note saved.", back=back)
    return run(request, lambda: payouts.act(pk, action, actor=request.user, note=data["note"], request=request).get_status_display(), "Withdrawal is now: {result}.", back=back)


@require_admin("payouts_review")
@require_GET
def payout_proof(request, pk: int):
    payout = get_object_or_404(PayoutRequest.objects.select_related("settlement"), pk=pk)
    settlement = getattr(payout, "settlement", None)
    if settlement is None:
        raise Http404("No proof recorded.")
    audit.record(action="payout.proof_downloaded", entity=payout, request=request)
    extension = settlement.proof.name.rsplit(".", 1)[-1]
    response = FileResponse(settlement.proof.open("rb"), content_type=CONTENT_TYPES.get(extension, "application/octet-stream"))
    response["Content-Disposition"] = f'attachment; filename="{payout.reference}.{extension}"'
    return response


@require_admin("payouts_review")
@require_GET
def payout_export(request):
    _, queryset = _payout_queryset(request)
    include_accounts = request.GET.get("status") == "processing" and has_admin_perm(request.user, "payouts_settle")
    audit.record(action="report.payouts_exported", request=request, after={"full_account_numbers": include_accounts})
    rows = (
        [p.reference, p.created_at.isoformat(), p.member.member_id, p.holder_name, p.bank_name, p.ifsc,
         decrypt(p.account_encrypted) if include_accounts else f"XXXX{p.account_last4}",
         from_paise(p.amount_paise), from_paise(p.fee_paise), from_paise(p.tax_paise), from_paise(p.net_paise), p.status,
         getattr(getattr(p, "settlement", None), "utr", "")]
        for p in queryset.iterator(chunk_size=500)
    )
    header = ["Reference", "Requested", "Member", "Holder", "Bank", "IFSC", "Account", "Amount", "Fee", "Tax", "Net", "Status", "UTR"]
    return csv_response("withdrawals.csv", header, rows)


class PayoutSettingsForm(ActionForm):
    enabled = forms.BooleanField(required=False, label="Accept withdrawal requests")
    minimum = forms.DecimalField(min_value=0, max_digits=MONEY_DIGITS, decimal_places=2, label="Minimum amount (₹)")
    maximum = forms.DecimalField(min_value=0, max_digits=MONEY_DIGITS, decimal_places=2, label="Maximum amount (₹, 0 = none)")
    max_open_requests = forms.IntegerField(min_value=1, max_value=20)
    flat_fee = forms.DecimalField(min_value=0, max_digits=MONEY_DIGITS, decimal_places=2, label="Flat fee (₹)")
    fee_percent = forms.DecimalField(min_value=0, max_value=100, decimal_places=2, label="Percentage fee (%)")
    tax_percent = forms.DecimalField(min_value=0, max_value=100, decimal_places=2, label="Tax withheld (%)", help_text="Confirm with your accountant.")
    require_kyc = forms.BooleanField(required=False, label="Require verified identity")
    require_verified_email = forms.BooleanField(required=False, label="Require verified email")


@require_admin("payouts_review")
def payout_settings(request):
    config: PayoutSettings = payouts.get_settings()
    url = reverse("dashboard:payout-settings")
    if request.method == "POST":
        if not has_admin_perm(request.user, "payouts_settle"):
            raise PermissionDenied
        data, failure = cleaned(request, PayoutSettingsForm, back=url)
        if failure:
            return failure

        def save():
            fields = ["enabled", "min_paise", "max_paise", "max_open_requests", "fee_flat_paise", "fee_bps", "tax_bps", "require_kyc", "require_verified_email"]
            before = {f: getattr(config, f) for f in fields}
            config.enabled = data["enabled"]
            config.min_paise, config.max_paise = to_paise(data["minimum"]), to_paise(data["maximum"])
            config.max_open_requests = data["max_open_requests"]
            config.fee_flat_paise = to_paise(data["flat_fee"])
            config.fee_bps, config.tax_bps = int(data["fee_percent"] * 100), int(data["tax_percent"] * 100)
            config.require_kyc, config.require_verified_email = data["require_kyc"], data["require_verified_email"]
            config.save()
            audit.record(action="payout.settings_changed", entity=config, before=before, after={f: getattr(config, f) for f in fields}, request=request)

        return run(request, save, "Withdrawal settings saved.", back=url)
    form = PayoutSettingsForm(initial={
        "enabled": config.enabled, "minimum": from_paise(config.min_paise), "maximum": from_paise(config.max_paise),
        "max_open_requests": config.max_open_requests, "flat_fee": from_paise(config.fee_flat_paise), "fee_percent": config.fee_bps / 100,
        "tax_percent": config.tax_bps / 100, "require_kyc": config.require_kyc, "require_verified_email": config.require_verified_email,
    })
    return page(request, title="Withdrawal settings", section="payouts", actions=[link("Withdrawals", "dashboard:payout-list")],
                blocks=[summary("Limits and charges", form)],
                operations=[Action("Edit limits and charges", url, "Save", form)] if has_admin_perm(request.user, "payouts_settle") else ())


# --- refunds and cash collection on an order -------------------------------------------------------
class RefundForm(ActionForm):
    amount = forms.DecimalField(min_value=Decimal("0.01"), max_digits=MONEY_DIGITS, decimal_places=2, label="Amount (₹)")
    method = forms.ChoiceField(choices=[("razorpay", "Back through Razorpay"), ("manual", "Already paid by bank, UPI or cash")])
    manual_reference = forms.CharField(required=False, max_length=80, label="Bank reference (manual only)")
    reason = forms.CharField(max_length=300)
    restock = forms.BooleanField(required=False, label="Return all items to stock (full refunds only)")
    transaction = forms.IntegerField(required=False, min_value=1, max_value=2**62, label="Payment record number (only for duplicate payments)")
    key = forms.CharField(widget=forms.HiddenInput)


class ReferenceForm(ActionForm):
    reference = forms.CharField(max_length=80, label="Courier remittance or receipt reference")


@require_admin("orders_manage")
@require_GET
def order_money(request, pk: int):
    order = get_object_or_404(Order, pk=pk)
    url = reverse("dashboard:order-money-action", args=[pk])
    cash_due = not order.paid_at and order.payment_transactions.filter(gateway_key="cod").exists()
    blocks = [
        details("Payment position", [
            ("Order total", f"₹{order.total_amount}"), ("Payment state", order.get_payment_state_display()), ("Paid on", order.paid_at),
            ("Received", format_inr(refunds.captured_paise(order))), ("Still refundable", format_inr(refunds.refundable_paise(order))),
        ]),
        table("Payment attempts", ["No.", "Method", "Amount", "Status", "Provider reference", "Flag"], [
            [t.pk, t.gateway_key, f"₹{t.amount}", t.get_status_display(), t.external_transaction_id,
             Cell(t.metadata.get("needs_refund"), tone="bad") if t.metadata.get("needs_refund") else None]
            for t in order.payment_transactions.all()
        ], note="Cash on delivery can be recorded once the order is marked delivered." if cash_due and order.order_status != "delivered" else ""),
        table("Refunds", ["Reference", "Amount", "Method", "Status", "Reason", "Provider / bank reference", "Last error"], [
            [r.reference, format_inr(r.amount_paise), r.get_method_display(), _pill(r.status, r.get_status_display()), r.reason,
             r.provider_refund_id or r.manual_reference, r.last_error] for r in order.refunds.all()
        ], empty="No refunds."),
    ]
    actions = []
    can_refund = has_admin_perm(request.user, "refunds_create")
    if cash_due and order.order_status == "delivered":
        actions.append(Action("Record cash collected on delivery", url, "Mark as paid", ReferenceForm(), {"action": "cod"},
                              confirm="Confirm this cash reached the business? Commissions will be calculated."))
    pending_online = order.payment_transactions.filter(gateway_key__startswith="razorpay", status__in=["pending", "authorized", "failed"])
    if pending_online and not order.paid_at:
        actions.append(button("Check with Razorpay", url, hidden={"action": "sync"}))
    if can_refund and refunds.refundable_paise(order) > 0:
        paid_online = order.payment_transactions.filter(gateway_key__startswith="razorpay", status="success").exists()
        initial = {"key": secrets.token_hex(16), "amount": from_paise(refunds.refundable_paise(order)), "method": "razorpay" if paid_online else "manual"}
        actions.append(Action("Refund", url, "Create refund", RefundForm(initial=initial),
                              {"action": "refund"}, confirm="Create this refund?", style="danger"))
    if can_refund:
        for refund in order.refunds.filter(method="razorpay", status="requested"):
            actions.append(button(f"Retry {refund.reference}", url, hidden={"action": "retry", "refund": refund.pk}))
    return page(request, title=f"Payments for {order.order_number}", section="orders", blocks=blocks, operations=actions,
                actions=[link("Back to order", "dashboard:order-detail", pk)])


@require_admin("orders_manage")
@require_POST
def order_money_action(request, pk: int):
    order = get_object_or_404(Order, pk=pk)
    back = reverse("dashboard:order-money", args=[pk])
    action = request.POST.get("action", "")
    if action in ("refund", "retry", "cod") and not has_admin_perm(request.user, "refunds_create"):
        audit.record(action="security.permission_denied", request=request, reason="refunds_create")
        raise PermissionDenied
    if action == "cod":
        data, failure = cleaned(request, ReferenceForm, back=back)
        return failure or run(request, lambda: payments.record_cod_collection(order, reference=data["reference"], actor=request.user, request=request), "Cash recorded.", back=back)
    if action == "sync":
        def sync():
            from payments import razorpay

            if not razorpay.is_configured():
                raise razorpay.GatewayError("Razorpay is not configured.")
            return payments.reconcile_pending_payments(older_than_minutes=0, newer_than_days=30)

        return run(request, sync, "Checked with Razorpay; {result} payment(s) settled.", back=back)
    if action == "retry":
        refund = get_object_or_404(Refund, pk=request.POST.get("refund"), order=order)
        return run(request, lambda: refunds.submit_to_provider(refund.pk).get_status_display(), "Refund status: {result}.", back=back)
    if action == "refund":
        data, failure = cleaned(request, RefundForm, back=back)
        if failure:
            return failure
        return run(request, lambda: refunds.request_refund(
            order, amount_paise=to_paise(data["amount"]), reason=data["reason"], key=data["key"], method=data["method"], actor=request.user,
            manual_reference=data["manual_reference"], restock=data["restock"], transaction_id=data["transaction"], request=request,
        ).reference, "Refund {result} recorded.", back=back)
    raise Http404
