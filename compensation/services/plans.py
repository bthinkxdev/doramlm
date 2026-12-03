"""Plan lifecycle: draft, testing, approval, activation, suspension, retirement."""

from __future__ import annotations

from django.conf import settings
from django.db import IntegrityError, transaction
from django.forms.models import model_to_dict
from django.utils import timezone

from audit import services as audit
from compensation.models import (
    EDITABLE_STATUSES,
    CompensationPlan,
    PlanStatus,
    PlanVersion,
    ReferralRule,
    RewardType,
    RowRule,
)
from core.exceptions import BusinessError

_TRANSITIONS = {
    PlanStatus.DRAFT: {PlanStatus.TESTING, PlanStatus.PENDING_APPROVAL, PlanStatus.RETIRED},
    PlanStatus.TESTING: {PlanStatus.DRAFT, PlanStatus.PENDING_APPROVAL, PlanStatus.RETIRED},
    PlanStatus.PENDING_APPROVAL: {PlanStatus.APPROVED, PlanStatus.DRAFT, PlanStatus.RETIRED},
    PlanStatus.APPROVED: {PlanStatus.ACTIVE, PlanStatus.RETIRED},
    PlanStatus.ACTIVE: {PlanStatus.SUSPENDED, PlanStatus.RETIRED},
    PlanStatus.SUSPENDED: {PlanStatus.ACTIVE, PlanStatus.RETIRED},
    PlanStatus.RETIRED: set(),
}


def _snapshot(version: PlanVersion) -> dict:
    data = model_to_dict(version, exclude=["id", "plan", "created_by", "approved_by"])
    data["referral_rules"] = [
        {"level": r.level, "category": r.category_id, "rate_bps": r.rate_bps} for r in version.referral_rules.all()
    ]
    data["row_rules"] = [model_to_dict(r, exclude=["id", "version"]) for r in version.row_rules.all()]
    return data


@transaction.atomic
def create_plan(*, code: str, name: str, description: str = "", actor, request=None) -> PlanVersion:
    try:
        plan = CompensationPlan.objects.create(code=code, name=name, description=description)
    except IntegrityError as exc:
        raise BusinessError("A plan with this code already exists.") from exc
    version = PlanVersion.objects.create(plan=plan, number=1, created_by=actor)
    audit.record(action="compensation.plan_created", actor=actor, entity=version, request=request)
    return version


@transaction.atomic
def new_version(source: PlanVersion, *, actor, request=None) -> PlanVersion:
    """Copy a version into a new draft. The source is left untouched."""
    plan = CompensationPlan.objects.select_for_update().get(pk=source.plan_id)
    number = plan.versions.order_by("-number").values_list("number", flat=True).first() + 1
    referral_rules = list(source.referral_rules.all())
    row_rules = list(source.row_rules.all())
    copy = PlanVersion.objects.get(pk=source.pk)
    copy.pk = None
    copy._state.adding = True
    copy.number = number
    copy.status = PlanStatus.DRAFT
    copy.legal_approval_reference = ""
    copy.effective_from = copy.effective_to = None
    copy.approved_by = None
    copy.approved_at = copy.activated_at = None
    copy.created_by = actor
    copy.save()
    for rule in [*referral_rules, *row_rules]:
        rule.pk = None
        rule._state.adding = True
        rule.version = copy
        rule.save()
    audit.record(
        action="compensation.version_created", actor=actor, entity=copy, after={"copied_from": source.pk}, request=request
    )
    return copy


def _locked_editable(version: PlanVersion) -> PlanVersion:
    locked = PlanVersion.objects.select_for_update().get(pk=version.pk)
    if locked.status not in EDITABLE_STATUSES:
        raise BusinessError(
            "Only draft or testing versions can be changed. Create a new version instead.", code="not_editable"
        )
    return locked


@transaction.atomic
def update_settings(version: PlanVersion, changes: dict, *, actor, request=None) -> PlanVersion:
    locked = _locked_editable(version)
    protected = {"status", "plan", "number", "created_by", "approved_by", "approved_at", "activated_at"}
    if protected & set(changes):
        raise BusinessError("Those fields cannot be edited directly.")
    before = {key: getattr(locked, key) for key in changes}
    for key, value in changes.items():
        setattr(locked, key, value)
    locked.save()
    audit.record(
        action="compensation.settings_changed",
        actor=actor,
        entity=locked,
        before=before,
        after=changes,
        request=request,
    )
    return locked


@transaction.atomic
def replace_rules(version: PlanVersion, *, referral=None, rows=None, actor, request=None) -> PlanVersion:
    """``referral``: [{level, rate_bps, category_id}]; ``rows``: [RowRule field dicts]."""
    locked = _locked_editable(version)
    before = _snapshot(locked)
    try:
        with transaction.atomic():
            if referral is not None:
                locked.referral_rules.all().delete()
                for data in referral:
                    rule = ReferralRule(version=locked, **data)
                    rule.full_clean(validate_unique=False, validate_constraints=False)
                    rule.save()
            if rows is not None:
                locked.row_rules.all().delete()
                for data in rows:
                    RowRule.objects.create(version=locked, **data)
    except IntegrityError as exc:
        raise BusinessError(
            "The rules are inconsistent: check for duplicate levels or rows, and give every reward an amount."
        ) from exc
    audit.record(
        action="compensation.rules_changed",
        actor=actor,
        entity=locked,
        before=before,
        after=_snapshot(locked),
        request=request,
    )
    return locked


def validation_problems(version: PlanVersion) -> list[str]:
    problems: list[str] = []
    if not (
        version.referral_enabled
        or version.binary_enabled
        or version.rows_enabled
        or version.joining_enabled
        or version.pair_enabled
    ):
        problems.append("Enable at least one earning type.")
    if version.joining_enabled and version.joining_bonus_paise <= 0:
        problems.append("Set the joining bonus amount.")
    if version.pair_enabled and version.pair_rate_paise <= 0:
        problems.append("Set the amount paid for each pair.")
    if version.referral_enabled:
        rules = list(version.referral_rules.all())
        general = {r.level: r.rate_bps for r in rules if r.category_id is None}
        levels = sorted({r.level for r in rules})
        if not levels:
            problems.append("Add referral level rates.")
        elif levels != list(range(1, levels[-1] + 1)):
            problems.append("Referral levels must start at 1 without gaps.")
        if not version.referral_max_total_bps:
            problems.append("Set the maximum total referral percentage.")
        categories = {r.category_id for r in rules}
        for category in categories:
            specific = {r.level: r.rate_bps for r in rules if r.category_id == category}
            total = sum({**general, **specific}.values())
            if total > version.referral_max_total_bps:
                problems.append(
                    f"Referral rates add up to {total / 100:g}%, above the {version.referral_max_total_bps / 100:g}% ceiling."
                )
                break
    if version.binary_enabled and not version.binary_rate_bps:
        problems.append("Set the binary commission rate.")
    if version.rows_enabled:
        rows = list(version.row_rules.all())
        if not rows:
            problems.append("Add row rules.")
        for rule in rows:
            if rule.criterion == "sales" and rule.min_pv <= 0:
                problems.append(f"Row {rule.row_number}: set the minimum personal volume.")
            if rule.reward_type == RewardType.NONE and rule.reward_amount:
                problems.append(f"Row {rule.row_number}: a row without a reward cannot have an amount.")
            if rule.reward_type != RewardType.NONE and rule.criterion in ("occupied", "registered"):
                problems.append(
                    f"Row {rule.row_number}: rewards for mere sign-ups are not allowed; "
                    "require activation, verification or sales."
                )
    return problems


@transaction.atomic
def transition(
    version: PlanVersion,
    target: str,
    *,
    actor,
    reason: str = "",
    legal_reference: str = "",
    effective_from=None,
    request=None,
) -> PlanVersion:
    locked = PlanVersion.objects.select_for_update().get(pk=version.pk)
    current = locked.status
    if target not in _TRANSITIONS[current]:
        raise BusinessError(f"A {locked.get_status_display().lower()} version cannot move to that state.", code="invalid_transition")
    if target in (PlanStatus.PENDING_APPROVAL, PlanStatus.APPROVED):
        problems = validation_problems(locked)
        if problems:
            raise BusinessError(" ".join(problems), code="invalid_plan")
    if target == PlanStatus.APPROVED:
        if settings.COMPENSATION_REQUIRE_SECOND_APPROVER and locked.created_by_id == actor.pk:
            raise BusinessError("A different person must approve this version.", code="second_approver_required")
        locked.approved_by = actor
        locked.approved_at = timezone.now()
    if target == PlanStatus.ACTIVE:
        reference = (legal_reference or locked.legal_approval_reference).strip()
        if not reference:
            raise BusinessError("Record the written legal approval before activating.", code="legal_approval_required")
        locked.legal_approval_reference = reference
        starts = effective_from or locked.effective_from or timezone.now()
        replacing = PlanVersion.objects.filter(status=PlanStatus.ACTIVE).exclude(pk=locked.pk)
        if starts > timezone.now() and replacing.exists():
            # Activation retires the current version at once; a later start would leave a gap in
            # which paid orders earn nothing, permanently.
            raise BusinessError(
                "Another version is active. Activate this one at the time it should take over.",
                code="activation_gap",
            )
        locked.effective_from = starts
        locked.activated_at = timezone.now()
        for previous in PlanVersion.objects.select_for_update().filter(status=PlanStatus.ACTIVE).exclude(pk=locked.pk):
            previous.status = PlanStatus.RETIRED
            previous.effective_to = timezone.now()
            previous.save(update_fields=["status", "effective_to", "updated_at"])
            audit.record(
                action="compensation.version_retired", actor=actor, entity=previous, reason=f"Replaced by {locked}", request=request
            )
    if target == PlanStatus.RETIRED:
        locked.effective_to = timezone.now()
    locked.status = target
    locked.save()
    audit.record(
        action=f"compensation.version_{target}",
        actor=actor,
        entity=locked,
        before={"status": current},
        after={"status": target, "legal_approval_reference": locked.legal_approval_reference},
        reason=reason,
        request=request,
    )
    return locked
