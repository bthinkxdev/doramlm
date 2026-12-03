"""Compensation plans, product eligibility, earnings and processing runs."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django import forms
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from audit import services as audit
from catalog.models import Category, Product
from compensation.models import (
    BinaryMatch,
    Commission,
    CommissionKind,
    CommissionRun,
    PairSettlement,
    PlanStatus,
    PlanVersion,
    ProductCompensation,
    RewardType,
    RowCriterion,
    RowEntitlement,
    Requirement,
)
from compensation.services import binary, earnings, pairs, plans
from core.csv_export import csv_response
from core.money import MAX_UNITS, MONEY_DIGITS, format_inr, from_paise, to_paise
from dashboard.access import has_admin_perm, require_admin
from dashboard.ops import (
    Action,
    ActionForm,
    Cell,
    button,
    cleaned,
    details,
    forms_block,
    link,
    member_cell,
    page,
    paginate,
    run,
    style_form,
    table,
)

_TONE = {"active": "ok", "approved": "ok", "released": "ok", "suspended": "bad", "retired": "bad", "reversed": "bad"}


def _pill(value, label):
    return Cell(label, tone=_TONE.get(value, "wait"))


class PlanForm(ActionForm):
    code = forms.SlugField(max_length=40)
    name = forms.CharField(max_length=120)
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))


class SettingsForm(forms.ModelForm):
    class Meta:
        model = PlanVersion
        exclude = ["plan", "number", "status", "effective_from", "effective_to", "legal_approval_reference",
                   "created_by", "approved_by", "approved_at", "activated_at"]
        labels = {
            "referral_max_total_bps": "Referral ceiling (basis points)",
            "referral_repurchase_only": "Referral commission on repurchases only",
            "referral_settlement": "Referral earnings are paid",
            "joining_enabled": "Joining bonus enabled",
            "joining_bonus_paise": "Joining bonus (paise)",
            "joining_requirement": "Sponsor needs, to receive the joining bonus",
            "pair_enabled": "Pair income enabled",
            "pair_rate_paise": "Paid per pair (paise)",
            "pair_weekly_cap": "Most pairs paid per member each Monday (0 = no limit)",
            "pair_requirement": "Member needs, to be paid pairs",
            "binary_rate_bps": "Binary rate on matched volume (basis points)",
            "referral_max_per_order_paise": "Referral cap per sponsor per order (paise)",
            "binary_match_step_paise": "Matching step (paise)",
            "binary_cap_paise": "Binary cap per member per cycle (paise)",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_form(self)


def _day_start(day: date | None) -> datetime | None:
    return timezone.make_aware(datetime.combine(day, time.min)) if day else None


def _row_line(rule) -> str:
    reward = from_paise(rule.reward_amount) if rule.reward_type == "cash" else rule.reward_amount
    parts = [rule.row_number, rule.criterion, rule.reward_type, reward, rule.beneficiary_requirement, rule.min_pv]
    first = timezone.localtime(rule.starts_at).date().isoformat() if rule.starts_at else ""
    last = timezone.localtime(rule.ends_at - timedelta(seconds=1)).date().isoformat() if rule.ends_at else ""
    optional = [rule.token_expiry_days or "", first, last]
    while optional and optional[-1] == "":
        optional.pop()
    return ", ".join(str(part) for part in [*parts, *optional])


class RulesForm(ActionForm):
    referral = forms.CharField(
        required=False, widget=forms.Textarea(attrs={"rows": 6}), label="Referral rates",
        help_text="One per line: level, percent[, category slug]. Example:  1, 5   or   1, 3, accessories",
    )
    rows = forms.CharField(
        required=False, widget=forms.Textarea(attrs={"rows": 6}), label="Row rules",
        help_text="One per line: row, criterion, reward type, reward, needs, minimum points, and optionally token "
        "expiry days, reward from date, reward until date (YYYY-MM-DD). Criteria: "
        + ", ".join(RowCriterion.values) + ". Reward types: none, cash (rupees), token. Needs: " + ", ".join(Requirement.values)
        + ". Example:  1, activated, token, 100, activated, 0, 365, 2027-01-01, 2027-12-31",
    )

    def clean_referral(self):
        categories = {c.slug: c.pk for c in Category.objects.all()}
        rules = []
        for number, line in enumerate(self.cleaned_data["referral"].splitlines(), 1):
            if not line.strip():
                continue
            parts = [p.strip() for p in line.split(",")]
            try:
                level, percent = int(parts[0]), Decimal(parts[1])
                bps = percent * 100
                if bps != bps.to_integral_value() or not 0 <= bps <= 10000 or not 1 <= level <= 20:
                    raise ValueError
                category = categories[parts[2]] if len(parts) > 2 and parts[2] else None
            except (ValueError, IndexError, KeyError, ArithmeticError) as exc:
                raise forms.ValidationError(f"Line {number} is not valid: {line}") from exc
            rules.append({"level": level, "rate_bps": int(bps), "category_id": category})
        return rules

    def clean_rows(self):
        rules = []
        for number, line in enumerate(self.cleaned_data["rows"].splitlines(), 1):
            if not line.strip():
                continue
            parts = [p.strip().lower() for p in line.split(",")]
            try:
                row, criterion, reward_type = int(parts[0]), parts[1], parts[2]
                reward = Decimal(parts[3] or "0")
                needs = parts[4] if len(parts) > 4 and parts[4] else Requirement.ACTIVATED
                min_pv = int(parts[5]) if len(parts) > 5 and parts[5] else 0
                expiry_days = int(parts[6]) if len(parts) > 6 and parts[6] else 0
                first_day = date.fromisoformat(parts[7]) if len(parts) > 7 and parts[7] else None
                last_day = date.fromisoformat(parts[8]) if len(parts) > 8 and parts[8] else None
                if not 0 <= expiry_days <= 36500 or len(parts) > 9 or (first_day and last_day and last_day < first_day):
                    raise ValueError
                if any(day and not 2000 <= day.year <= 2999 for day in (first_day, last_day)):
                    raise ValueError
                if criterion not in RowCriterion.values or reward_type not in RewardType.values or needs not in Requirement.values:
                    raise ValueError
                if not 0 <= reward <= MAX_UNITS or not 0 <= min_pv <= MAX_UNITS or not 1 <= row <= 30:
                    raise ValueError
                if reward_type == "token" and reward != reward.to_integral_value():
                    raise ValueError
                amount = to_paise(reward) if reward_type == "cash" else int(reward)
            except (ValueError, IndexError, ArithmeticError) as exc:
                raise forms.ValidationError(f"Line {number} is not valid: {line}") from exc
            rules.append({"row_number": row, "criterion": criterion, "reward_type": reward_type,
                          "reward_amount": amount, "beneficiary_requirement": needs, "min_pv": min_pv,
                          "token_expiry_days": expiry_days, "starts_at": _day_start(first_day),
                          # The last day is included: rewards stop at the following midnight.
                          "ends_at": _day_start(last_day + timedelta(days=1)) if last_day else None})
        return rules


class TransitionForm(ActionForm):
    reason = forms.CharField(required=False, max_length=300, label="Note")


class ActivateForm(ActionForm):
    legal_reference = forms.CharField(max_length=200, label="Written legal approval reference")
    effective_from = forms.DateTimeField(required=False, help_text="Leave empty to start now.",
                                         widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))


@require_admin("compensation_view")
@require_GET
def plan_list(request):
    versions = PlanVersion.objects.select_related("plan", "approved_by")
    rows = [
        [Cell(str(v), url=reverse("dashboard:plan-version", args=[v.pk])), _pill(v.status, v.get_status_display()),
         v.effective_from, v.approved_by, v.legal_approval_reference]
        for v in versions
    ]
    return page(request, title="Compensation plans", section="compensation",
                subtitle="Nothing is earned unless a version is active. Activation needs written legal approval.",
                actions=[link("Product eligibility", "dashboard:product-compensation"), link("Earnings", "dashboard:commissions")],
                blocks=[
                    table("Versions", ["Version", "State", "Effective from", "Approved by", "Legal reference"], rows, empty="No plans yet."),
                    forms_block("New plan", [Action("Create a plan", reverse("dashboard:plan-create"), "Create draft", PlanForm(), collapsed=True)])
                    if has_admin_perm(request.user, "compensation_manage") else None,
                ])


@require_admin("compensation_manage")
@require_POST
def plan_create(request):
    back = reverse("dashboard:plan-list")
    data, failure = cleaned(request, PlanForm, back=back)
    if failure:
        return failure
    return run(request, lambda: plans.create_plan(actor=request.user, request=request, **data), "Created {result}.", back=back)


def _rules_text(version):
    slugs = dict(Category.objects.values_list("pk", "slug"))
    referral = "\n".join(
        f"{r.level}, {r.rate_bps / 100:g}" + (f", {slugs[r.category_id]}" if r.category_id else "") for r in version.referral_rules.all()
    )
    rows = "\n".join(_row_line(r) for r in version.row_rules.all())
    return referral, rows


def _setting_text(version, name: str):
    """A saved plan setting as a person reads it: the choice's label, Yes or No, or the value."""
    value = getattr(version, name)
    if isinstance(value, bool):
        return "Yes" if value else "No"
    display = getattr(version, f"get_{name}_display", None)
    return display() if display else value


_STEPS = {
    "draft": [("testing", "Move to testing"), ("pending_approval", "Submit for approval"), ("retired", "Retire")],
    "testing": [("draft", "Back to draft"), ("pending_approval", "Submit for approval"), ("retired", "Retire")],
    "pending_approval": [("approved", "Approve"), ("draft", "Send back to draft"), ("retired", "Retire")],
    "approved": [("retired", "Retire")],
    "active": [("suspended", "Suspend"), ("retired", "Retire")],
    "suspended": [("retired", "Retire")],
    "retired": [],
}


def _transition_permission(target: str) -> str:
    return "compensation_approve" if target in ("approved", "active", "suspended", "retired") else "compensation_manage"


@require_admin("compensation_view")
@require_GET
def plan_version(request, pk: int):
    version = get_object_or_404(PlanVersion.objects.select_related("plan", "created_by", "approved_by"), pk=pk)
    url = reverse("dashboard:plan-version-action", args=[pk])
    problems = plans.validation_problems(version)
    blocks = [
        details("State", [
            ("State", _pill(version.status, version.get_status_display())), ("Created by", version.created_by),
            ("Approved by", version.approved_by), ("Effective from", version.effective_from),
            ("Legal reference", version.legal_approval_reference),
            ("Checks", Cell("Ready" if not problems else "\n".join(problems), tone="" if problems else "ok")),
        ]),
        table("Referral rates", ["Level", "Category", "Rate"], [
            [r.level, r.category or "All other", f"{r.rate_bps / 100:g}%"] for r in version.referral_rules.select_related("category")
        ], empty="No referral rates."),
        table("Row rules", ["Row", "Positions", "Qualifies when", "Reward", "Beneficiary"], [
            [r.row_number, r.required_positions, r.get_criterion_display(),
             format_inr(r.reward_amount) if r.reward_type == "cash" else (f"{r.reward_amount} tokens" if r.reward_type == "token" else "None"),
             r.get_beneficiary_requirement_display()] for r in version.row_rules.all()
        ], empty="No row rules."),
    ]
    steps = [
        button(label, url, hidden={"target": target}, confirm=f"{label} this version?",
               style="primary" if target in ("approved", "pending_approval") else "outline-secondary")
        for target, label in _STEPS[version.status]
        if has_admin_perm(request.user, _transition_permission(target))
    ]
    if version.status in ("approved", "suspended") and has_admin_perm(request.user, "compensation_approve"):
        steps.insert(0, Action("Activate", url, "Activate version",
                               ActivateForm(initial={"legal_reference": version.legal_approval_reference}), {"target": "active"},
                               confirm="Activate this version? It will start creating real earnings and retire the current one."))
    if has_admin_perm(request.user, "compensation_manage"):
        steps.append(button("Copy into a new draft", url, hidden={"target": "copy"}))
    blocks.append(forms_block("Lifecycle", steps))
    if version.is_editable and has_admin_perm(request.user, "compensation_manage"):
        referral, rows = _rules_text(version)
        blocks.append(forms_block("Edit this version", [
            Action("Rates and rows", url, "Save rules", RulesForm(initial={"referral": referral, "rows": rows}), {"target": "rules"}),
            Action("Plan settings", url, "Save settings", SettingsForm(instance=version), {"target": "settings"}),
        ]))
    else:
        blocks.append(details("Settings", [(f.label, _setting_text(version, f.name)) for f in SettingsForm(instance=version)]))
    return page(request, title=str(version), section="compensation", blocks=blocks, actions=[link("All plans", "dashboard:plan-list")])


@require_admin("compensation_view")
@require_POST
def plan_version_action(request, pk: int):
    version = get_object_or_404(PlanVersion, pk=pk)
    back = reverse("dashboard:plan-version", args=[pk])
    target = request.POST.get("target", "")
    required = "compensation_manage" if target in ("rules", "settings", "copy") else _transition_permission(target)
    if not has_admin_perm(request.user, required):
        audit.record(action="security.permission_denied", request=request, reason=f"{required}: plan {target}")
        raise PermissionDenied
    if target == "copy":
        return run(request, lambda: plans.new_version(version, actor=request.user, request=request), "Created {result}.", back=reverse("dashboard:plan-list"))
    if target == "rules":
        data, failure = cleaned(request, RulesForm, back=back)
        return failure or run(request, lambda: plans.replace_rules(version, referral=data["referral"], rows=data["rows"], actor=request.user, request=request), "Rules saved.", back=back)
    if target == "settings":
        original = PlanVersion.objects.get(pk=pk)
        form = SettingsForm(request.POST, instance=version)
        if not form.is_valid():
            from django.contrib import messages
            from django.shortcuts import redirect

            messages.error(request, " ".join(f"{k}: {' '.join(v)}" for k, v in form.errors.items()))
            return redirect(back)
        changes = {name: form.cleaned_data[name] for name in form.changed_data}
        return run(request, lambda: plans.update_settings(original, changes, actor=request.user, request=request), "Settings saved.", back=back)
    if target not in PlanStatus.values:
        raise Http404
    extra = {}
    if target == "active":
        data, failure = cleaned(request, ActivateForm, back=back)
        if failure:
            return failure
        extra = data
    return run(request, lambda: plans.transition(version, target, actor=request.user, request=request, **extra).get_status_display(), "Version is now: {result}.", back=back)


# --- product eligibility --------------------------------------------------------------------------
class ProductForm(ActionForm):
    product = forms.ModelChoiceField(queryset=Product.objects.order_by("name"))
    referral_eligible = forms.BooleanField(required=False, initial=True, label="Earns referral commission")
    commissionable_percent = forms.DecimalField(min_value=0, max_value=100, decimal_places=2, initial=100, label="Commissionable share of price (%)")
    binary_eligible = forms.BooleanField(required=False)
    bv_rupees = forms.DecimalField(min_value=0, max_digits=MONEY_DIGITS, decimal_places=2, initial=0, label="Business volume per unit (₹)")
    pv = forms.IntegerField(min_value=0, max_value=MAX_UNITS, initial=0, label="Personal volume points per unit")
    token_redeemable = forms.BooleanField(required=False)


@require_admin("compensation_view")
@require_GET
def product_compensation(request):
    page_obj = paginate(request, ProductCompensation.objects.select_related("product").order_by("product__name"))
    can_edit = has_admin_perm(request.user, "compensation_manage")
    return page(request, title="Product eligibility", section="compensation",
                subtitle="Every product earns referral commission on its full price unless it is switched off here. "
                         "Changes apply to orders created afterwards; existing orders keep their snapshot.",
                actions=[link("Plans", "dashboard:plan-list")],
                blocks=[
                    table("", ["Product", "Referral", "Commissionable", "Binary", "BV per unit", "PV", "Tokens"], [
                        [c.product.name, "Yes" if c.referral_eligible else "No", f"{c.commissionable_bps / 100:g}%",
                         "Yes" if c.binary_eligible else "No", format_inr(c.bv_paise), c.pv, "Yes" if c.token_redeemable else "No"]
                        for c in page_obj.object_list
                    ], page=page_obj, empty="No product has special settings. All products earn referral commission on their full price."),
                    forms_block("Set a product", [Action("Product settings", reverse("dashboard:product-compensation-save"), "Save", ProductForm())]) if can_edit else None,
                ])


@require_admin("compensation_manage")
@require_POST
def product_compensation_save(request):
    back = reverse("dashboard:product-compensation")
    data, failure = cleaned(request, ProductForm, back=back)
    if failure:
        return failure

    def save():
        values = {
            "referral_eligible": data["referral_eligible"], "commissionable_bps": int(data["commissionable_percent"] * 100),
            "binary_eligible": data["binary_eligible"], "bv_paise": to_paise(data["bv_rupees"]), "pv": data["pv"],
            "token_redeemable": data["token_redeemable"],
        }
        before = ProductCompensation.objects.filter(product=data["product"]).values(*values).first()
        record, _ = ProductCompensation.objects.update_or_create(product=data["product"], defaults=values)
        audit.record(action="compensation.product_changed", entity=record, before=before, after=values, request=request)
        return data["product"].name

    return run(request, save, "Saved {result}.", back=back)


# --- earnings and processing ----------------------------------------------------------------------
class EarningFilter(ActionForm):
    kind = forms.ChoiceField(required=False, choices=[("", "All"), *CommissionKind.choices])
    status = forms.ChoiceField(required=False, choices=[("", "All"), ("pending", "Pending"), ("released", "Released"), ("reversed", "Reversed")])
    member = forms.CharField(required=False, label="Member ID")


def _earnings(request):
    form = EarningFilter(request.GET or None)
    queryset = Commission.objects.select_related("beneficiary", "order", "version__plan")
    if form.is_valid():
        if form.cleaned_data["kind"]:
            queryset = queryset.filter(kind=form.cleaned_data["kind"])
        if form.cleaned_data["status"]:
            queryset = queryset.filter(status=form.cleaned_data["status"])
        if form.cleaned_data["member"]:
            queryset = queryset.filter(beneficiary__member_id__iexact=form.cleaned_data["member"].strip())
    return form, queryset


@require_admin("compensation_view")
@require_GET
def commissions(request):
    form, queryset = _earnings(request)
    page_obj = paginate(request, queryset)
    process = reverse("dashboard:compensation-process")
    runs = CommissionRun.objects.select_related("order", "version__plan").order_by("-id")[:15]
    can_run = has_admin_perm(request.user, "system_manage") or has_admin_perm(request.user, "compensation_approve")
    return page(request, title="Earnings", section="compensation", filters=form,
                actions=[link("Export CSV", "dashboard:commission-export", query=request.GET.urlencode()), link("Plans", "dashboard:plan-list")],
                blocks=[
                    table("", ["Date", "Member", "Type", "Order", "Base", "Rate", "Amount", "Reversed", "Status", "Version"], [
                        [c.created_at, member_cell(c.beneficiary),
                         c.get_kind_display() + (f" L{c.level}" if c.level else ""), c.order.order_number if c.order else None,
                         format_inr(c.base_paise), f"{c.rate_bps / 100:g}%", format_inr(c.amount_paise), format_inr(c.reversed_paise),
                         _pill(c.status, c.get_status_display()), str(c.version)] for c in page_obj.object_list
                    ], page=page_obj, empty="No earnings."),
                    table("Recent order calculations", ["Order", "Version", "Commissionable", "Volume", "Note", "Levels not paid"], [
                        [r.order.order_number, str(r.version) if r.version else None, format_inr(r.commissionable_paise), format_inr(r.bv_paise), r.note,
                         "\n".join(f"{'L' if isinstance(s.get('level'), int) else ''}{s.get('level')}: {s.get('member') or '—'}, {s.get('reason')}" for s in r.skipped)] for r in runs
                    ]),
                    table("Recent pair payments", ["Week of", "Member", "Pairs", "Amount"], [
                        [s.monday, member_cell(s.member), s.pairs, format_inr(s.amount_paise)]
                        for s in PairSettlement.objects.select_related("member")[:15]
                    ], note="Pairs completed before a Monday are paid that Monday, up to the plan's weekly cap."),
                    table("Recent binary matches", ["Cycle", "Member", "Left", "Right", "Commission", "Capped"], [
                        [m.cycle_key, member_cell(m.member), format_inr(m.left_paise), format_inr(m.right_paise), format_inr(m.commission_paise), "Yes" if m.capped else "No"]
                        for m in BinaryMatch.objects.select_related("member")[:15]
                    ]),
                    table("Recent row rewards", ["Date", "Member", "Row", "Reward", "State"], [
                        [e.created_at, member_cell(e.member), e.row_number,
                         format_inr(e.reward_amount) if e.reward_type == "cash" else f"{e.reward_amount} tokens", e.get_status_display()]
                        for e in RowEntitlement.objects.select_related("member").order_by("-id")[:15]
                    ]),
                    forms_block("Processing", [
                        button("Release earnings that are due", process, hidden={"job": "release"}),
                        button("Run binary matching now", process, hidden={"job": "binary"}, confirm="Run matching for the current cycle?"),
                        button("Pay this week's pairs now", process, hidden={"job": "pairs"}, confirm="Pay the pairs due this Monday? It does nothing if they were already paid."),
                    ]) if can_run else None,
                ])


@require_admin("compensation_view")
@require_POST
def compensation_process(request):
    if not (has_admin_perm(request.user, "system_manage") or has_admin_perm(request.user, "compensation_approve")):
        raise PermissionDenied
    back = reverse("dashboard:commissions")
    job = request.POST.get("job")
    jobs = {
        "release": (earnings.release_due, "Released {result} earning(s)."),
        "binary": (binary.run_matching, "Created {result} match(es)."),
        "pairs": (pairs.run_settlement, "Paid pairs to {result} member(s)."),
    }
    if job not in jobs:
        raise Http404
    func, message = jobs[job]
    audit.record(action=f"compensation.job_{job}", request=request)
    return run(request, func, message, back=back)


@require_admin("compensation_view")
@require_GET
def commission_export(request):
    _, queryset = _earnings(request)
    audit.record(action="report.commissions_exported", request=request)
    rows = (
        [c.pk, c.created_at.isoformat(), c.beneficiary.member_id, c.kind, c.level, c.order.order_number if c.order else "",
         from_paise(c.base_paise), c.rate_bps, from_paise(c.amount_paise), from_paise(c.reversed_paise), c.status, str(c.version)]
        for c in queryset.iterator(chunk_size=500)
    )
    header = ["ID", "Created", "Member", "Type", "Level", "Order", "Base INR", "Rate bps", "Amount INR", "Reversed INR", "Status", "Plan version"]
    return csv_response("earnings.csv", header, rows)
