"""
Versioned compensation plans and every calculation made under them.

No rate lives in code. A version's rules can change only while it is a draft or in testing
(database trigger), and each earning records the version that produced it.
"""

from datetime import date

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from core.models import TimeStampedModel
from network.models import Strategy


class PlanStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    TESTING = "testing", "Testing"
    PENDING_APPROVAL = "pending_approval", "Awaiting approval"
    APPROVED = "approved", "Approved"
    ACTIVE = "active", "Active"
    SUSPENDED = "suspended", "Suspended"
    RETIRED = "retired", "Retired"


EDITABLE_STATUSES = (PlanStatus.DRAFT, PlanStatus.TESTING)


class Requirement(models.TextChoices):
    """What a beneficiary must be to receive an earning."""

    ACTIVE = "active", "Account in good standing"
    ACTIVATED = "activated", "Activated member"
    KYC_VERIFIED = "kyc_verified", "Activated and identity verified"


class UnqualifiedRule(models.TextChoices):
    SKIP = "skip", "The level is not paid"
    COMPRESS = "compress", "Move up to the next qualified sponsor"


class Cycle(models.TextChoices):
    DAILY = "daily", "Daily"
    WEEKLY = "weekly", "Weekly"


class ReferralSettlement(models.TextChoices):
    HOLDING = "holding", "After the holding days"
    MONTHLY = "monthly", "On the 1st of the next month"


class RowReversalPolicy(models.TextChoices):
    KEEP = "keep", "Keep rewards already granted"
    REVERSE = "reverse", "Reverse the reward when the row no longer qualifies"


class CompensationPlan(TimeStampedModel):
    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)

    def __str__(self) -> str:
        return self.name


_staff = {"to": settings.AUTH_USER_MODEL, "null": True, "blank": True, "on_delete": models.PROTECT, "related_name": "+"}


class PlanVersion(TimeStampedModel):
    plan = models.ForeignKey(CompensationPlan, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=20, choices=PlanStatus.choices, default=PlanStatus.DRAFT, db_index=True)
    effective_from = models.DateTimeField(null=True, blank=True)
    effective_to = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)

    commission_holding_days = models.PositiveSmallIntegerField(
        default=7, help_text="Earnings stay pending this long. A monthly referral plan pays on the 1st instead."
    )
    activation_min_pv = models.PositiveIntegerField(
        default=0, help_text="Personal volume that activates a member automatically. 0 = manual activation only."
    )
    placement_strategy = models.CharField(
        max_length=10,
        choices=[(s, s.title()) for s in Strategy.CHOICES],
        default=Strategy.BALANCED,
    )

    referral_enabled = models.BooleanField(default=False)
    referral_requirement = models.CharField(max_length=14, choices=Requirement.choices, default=Requirement.ACTIVATED)
    referral_min_pv = models.PositiveIntegerField(default=0, help_text="Lifetime personal volume a sponsor needs.")
    referral_unqualified_rule = models.CharField(
        max_length=10, choices=UnqualifiedRule.choices, default=UnqualifiedRule.SKIP
    )
    referral_max_total_bps = models.PositiveIntegerField(
        default=0, help_text="Ceiling on all levels together, as basis points of eligible sales (100 = 1%)."
    )
    referral_max_per_order_paise = models.BigIntegerField(
        default=0, help_text="Most one sponsor can earn from one order, in paise. 0 = no limit."
    )
    retail_referrer_is_level_one = models.BooleanField(
        default=True, help_text="For retail customers, the referring member receives level 1."
    )
    referral_repurchase_only = models.BooleanField(
        default=False,
        help_text="Pay referral commission only on a member's purchases after the one that activated them.",
    )
    referral_settlement = models.CharField(
        max_length=10,
        choices=ReferralSettlement.choices,
        default=ReferralSettlement.HOLDING,
        help_text="When referral earnings reach the available balance. Monthly never pays before the holding days end.",
    )

    joining_enabled = models.BooleanField(default=False)
    joining_bonus_paise = models.BigIntegerField(
        default=0, help_text="Paid at once to the sponsor when a member they referred is activated by a purchase."
    )
    joining_requirement = models.CharField(max_length=14, choices=Requirement.choices, default=Requirement.ACTIVATED)

    pair_enabled = models.BooleanField(default=False)
    pair_rate_paise = models.BigIntegerField(
        default=0, help_text="Paid for each pair: one activated person on the left and one on the right in the same row."
    )
    pair_weekly_cap = models.PositiveIntegerField(
        default=0, help_text="Most pairs paid per member each Monday. The rest carry to the next Monday. 0 = no limit."
    )
    pair_requirement = models.CharField(max_length=14, choices=Requirement.choices, default=Requirement.ACTIVATED)

    binary_enabled = models.BooleanField(default=False)
    binary_rate_bps = models.PositiveIntegerField(default=0)
    binary_left_ratio = models.PositiveSmallIntegerField(default=1)
    binary_right_ratio = models.PositiveSmallIntegerField(default=1)
    binary_match_step_paise = models.BigIntegerField(default=100, help_text="Volume is matched in whole steps.")
    binary_cycle = models.CharField(max_length=6, choices=Cycle.choices, default=Cycle.DAILY)
    binary_carry_forward = models.BooleanField(default=True)
    binary_cap_paise = models.BigIntegerField(default=0, help_text="Most per member per cycle. 0 = no limit.")
    binary_cap_flushes_volume = models.BooleanField(
        default=False, help_text="When capped: consume all matched volume (on) or keep the excess (off)."
    )
    binary_requirement = models.CharField(max_length=14, choices=Requirement.choices, default=Requirement.ACTIVATED)
    binary_needs_direct_each_leg = models.BooleanField(default=True)

    rows_enabled = models.BooleanField(default=False)
    row_reversal_policy = models.CharField(
        max_length=8, choices=RowReversalPolicy.choices, default=RowReversalPolicy.REVERSE
    )

    legal_approval_reference = models.CharField(
        max_length=200, blank=True, help_text="Written legal approval for this version. Required to activate."
    )
    created_by = models.ForeignKey(**_staff)
    approved_by = models.ForeignKey(**_staff)
    approved_at = models.DateTimeField(null=True, blank=True)
    activated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["plan_id", "-number"]
        constraints = [
            models.UniqueConstraint(fields=["plan", "number"], name="plan_version_number_uniq"),
            models.UniqueConstraint(fields=["status"], condition=Q(status="active"), name="plan_single_active_version"),
            models.CheckConstraint(
                condition=Q(referral_max_total_bps__lte=10000, binary_rate_bps__lte=10000),
                name="plan_rates_within_100pct",
            ),
            models.CheckConstraint(
                condition=Q(binary_left_ratio__gt=0, binary_right_ratio__gt=0, binary_match_step_paise__gt=0),
                name="plan_binary_ratio_positive",
            ),
            models.CheckConstraint(
                condition=~Q(status="active") | ~Q(legal_approval_reference=""),
                name="plan_active_requires_legal_reference",
            ),
            models.CheckConstraint(
                condition=Q(joining_bonus_paise__gte=0, pair_rate_paise__gte=0),
                name="plan_income_amounts_non_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.plan.name} v{self.number}"

    @property
    def is_editable(self) -> bool:
        """Draft and testing versions only, unless the site is unlocked for testing and demonstration."""
        return self.status in EDITABLE_STATUSES or settings.COMPENSATION_UNLOCKED_FOR_TESTING


class ReferralRule(models.Model):
    version = models.ForeignKey(PlanVersion, on_delete=models.CASCADE, related_name="referral_rules")
    level = models.PositiveSmallIntegerField()
    category = models.ForeignKey(
        "catalog.Category",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text="Leave empty for the rate that applies to all other categories.",
    )
    rate_bps = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["level", "category_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "level", "category"], nulls_distinct=False, name="referral_rule_uniq"
            ),
            models.CheckConstraint(condition=Q(level__gte=1, level__lte=20), name="referral_level_range"),
            models.CheckConstraint(condition=Q(rate_bps__lte=10000), name="referral_rate_range"),
        ]


class RowCriterion(models.TextChoices):
    OCCUPIED = "occupied", "Position is occupied"
    REGISTERED = "registered", "Member in good standing"
    VERIFIED = "verified", "Identity verified"
    ACTIVATED = "activated", "Activated"
    SALES = "sales", "Reached minimum personal volume"


class RewardType(models.TextChoices):
    NONE = "none", "No reward"
    CASH = "cash", "Cash"
    TOKEN = "token", "Tokens"


class RowRule(models.Model):
    version = models.ForeignKey(PlanVersion, on_delete=models.CASCADE, related_name="row_rules")
    row_number = models.PositiveSmallIntegerField()
    criterion = models.CharField(max_length=12, choices=RowCriterion.choices)
    min_pv = models.PositiveIntegerField(default=0)
    reward_type = models.CharField(max_length=6, choices=RewardType.choices, default=RewardType.NONE)
    reward_amount = models.BigIntegerField(default=0, help_text="Paise for cash, whole tokens for tokens.")
    beneficiary_requirement = models.CharField(max_length=14, choices=Requirement.choices, default=Requirement.ACTIVATED)
    token_expiry_days = models.PositiveIntegerField(default=0, help_text="0 = tokens do not expire.")
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["row_number"]
        constraints = [
            models.UniqueConstraint(fields=["version", "row_number"], name="row_rule_uniq"),
            models.CheckConstraint(condition=Q(row_number__gte=1, row_number__lte=30), name="row_rule_range"),
            models.CheckConstraint(
                condition=Q(reward_type="none", reward_amount=0)
                | (~Q(reward_type="none") & Q(reward_amount__gt=0)),
                name="row_rule_reward_consistent",
            ),
        ]

    @property
    def required_positions(self) -> int:
        return 2**self.row_number


class ProductCompensation(TimeStampedModel):
    """
    Per-product settings. A product without this record earns referral commission on its whole
    price; binary volume and personal volume need a record.
    """

    product = models.OneToOneField("catalog.Product", on_delete=models.CASCADE, related_name="compensation")
    referral_eligible = models.BooleanField(
        default=True, help_text="Switch off to keep this product out of referral commission."
    )
    commissionable_bps = models.PositiveIntegerField(default=10000, help_text="Share of the selling price that is commissionable.")
    binary_eligible = models.BooleanField(default=False)
    bv_paise = models.BigIntegerField(default=0, help_text="Business volume per unit, in paise.")
    pv = models.PositiveIntegerField(default=0, help_text="Personal volume points per unit.")
    token_redeemable = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(commissionable_bps__lte=10000, bv_paise__gte=0), name="product_comp_range"
            )
        ]


class OrderLineCompensation(models.Model):
    """Snapshot taken when the order is created; later product changes do not touch it."""

    order_item = models.OneToOneField("orders.OrderItem", on_delete=models.CASCADE, related_name="compensation")
    quantity = models.PositiveIntegerField()
    net_paise = models.BigIntegerField()
    referral_eligible = models.BooleanField()
    commissionable_paise = models.BigIntegerField()
    binary_eligible = models.BooleanField()
    bv_paise = models.BigIntegerField()
    pv = models.BigIntegerField()


class AttributionKind(models.TextChoices):
    SELF = "self", "Member's own purchase"
    REFERRAL = "referral", "Retail customer referred by a member"


class OrderAttribution(models.Model):
    order = models.OneToOneField("orders.Order", on_delete=models.CASCADE, related_name="attribution")
    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="attributed_orders")
    kind = models.CharField(max_length=10, choices=AttributionKind.choices)
    created_at = models.DateTimeField(auto_now_add=True)


class CommissionRun(models.Model):
    """One per paid order: the idempotency gate and the record of why nothing was paid."""

    order = models.OneToOneField("orders.Order", on_delete=models.PROTECT, related_name="commission_run")
    version = models.ForeignKey(PlanVersion, null=True, on_delete=models.PROTECT, related_name="runs")
    note = models.CharField(max_length=255, blank=True)
    commissionable_paise = models.BigIntegerField(default=0)
    bv_paise = models.BigIntegerField(default=0)
    pv = models.BigIntegerField(default=0)
    skipped = models.JSONField(default=list, help_text="Levels not paid, with reasons.")
    created_at = models.DateTimeField(auto_now_add=True)


class BinaryAccount(models.Model):
    """Lock target and projection of unmatched volume on each leg."""

    member = models.OneToOneField("members.Member", on_delete=models.PROTECT, related_name="binary_account")
    left_paise = models.BigIntegerField(default=0)
    right_paise = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(left_paise__gte=0, right_paise__gte=0), name="binary_volume_non_negative")
        ]


class BinaryMatch(models.Model):
    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="binary_matches")
    version = models.ForeignKey(PlanVersion, on_delete=models.PROTECT, related_name="+")
    cycle_key = models.CharField(max_length=20)
    left_paise = models.BigIntegerField()
    right_paise = models.BigIntegerField()
    matched_paise = models.BigIntegerField()
    commission_paise = models.BigIntegerField()
    capped = models.BooleanField(default=False)
    left_reversed_paise = models.BigIntegerField(default=0)
    right_reversed_paise = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [models.UniqueConstraint(fields=["member", "cycle_key"], name="binary_one_match_per_cycle")]


class VolumeType(models.TextChoices):
    CREDIT = "credit", "Sales volume"
    MATCH = "match", "Matched"
    FLUSH = "flush", "Expired at cycle end"
    RESTORE = "restore", "Restored after reversal"
    REVERSAL = "reversal", "Reversed after refund"


class BinaryVolumeEntry(models.Model):
    """Append-only (database trigger). Every entry traces to an order or a match."""

    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="volume_entries")
    side = models.CharField(max_length=1)
    entry_type = models.CharField(max_length=8, choices=VolumeType.choices)
    amount_paise = models.BigIntegerField()
    order = models.ForeignKey("orders.Order", null=True, on_delete=models.PROTECT, related_name="+")
    source_member = models.ForeignKey("members.Member", null=True, on_delete=models.PROTECT, related_name="+")
    match = models.ForeignKey(BinaryMatch, null=True, on_delete=models.PROTECT, related_name="entries")
    reverses = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="reversals")
    idempotency_key = models.CharField(max_length=160, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["member", "side", "id"], name="volume_member_side_idx"),
            models.Index(fields=["order"], name="volume_order_idx"),
        ]
        constraints = [models.CheckConstraint(condition=Q(side__in=["L", "R"]), name="volume_side")]


class BinaryAllocation(models.Model):
    """Which sales volume a match (or flush) consumed, so refunds can undo exactly that."""

    credit = models.ForeignKey(BinaryVolumeEntry, on_delete=models.PROTECT, related_name="allocations")
    match = models.ForeignKey(BinaryMatch, null=True, on_delete=models.PROTECT, related_name="allocations")
    amount_paise = models.BigIntegerField()
    released_paise = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(released_paise__gte=0, released_paise__lte=F("amount_paise")),
                name="allocation_release_range",
            )
        ]


class PersonalVolumeEntry(models.Model):
    """Append-only (database trigger)."""

    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="personal_volume")
    order = models.ForeignKey("orders.Order", on_delete=models.PROTECT, related_name="+")
    pv = models.BigIntegerField()
    idempotency_key = models.CharField(max_length=160, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)


class RowProgress(models.Model):
    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="row_progress")
    version = models.ForeignKey(PlanVersion, on_delete=models.PROTECT, related_name="+")
    row_number = models.PositiveSmallIntegerField()
    required = models.BigIntegerField()
    occupied = models.BigIntegerField(default=0)
    qualified = models.BigIntegerField(default=0)
    completed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["member_id", "row_number"]
        constraints = [
            models.UniqueConstraint(fields=["member", "version", "row_number"], name="row_progress_uniq")
        ]


class RowEvent(models.Model):
    """Append-only history of qualification and its withdrawal."""

    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="row_events")
    version = models.ForeignKey(PlanVersion, on_delete=models.PROTECT, related_name="+")
    row_number = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=10)  # completed | revoked
    qualified = models.BigIntegerField()
    required = models.BigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]


class EntitlementStatus(models.TextChoices):
    GRANTED = "granted", "Granted"
    REVERSED = "reversed", "Reversed"


class RowEntitlement(TimeStampedModel):
    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="row_entitlements")
    row_number = models.PositiveSmallIntegerField()
    version = models.ForeignKey(PlanVersion, on_delete=models.PROTECT, related_name="+")
    event = models.ForeignKey(RowEvent, on_delete=models.PROTECT, related_name="+")
    reward_type = models.CharField(max_length=6, choices=RewardType.choices)
    reward_amount = models.BigIntegerField()
    status = models.CharField(max_length=10, choices=EntitlementStatus.choices, default=EntitlementStatus.GRANTED)
    token_entry = models.ForeignKey("tokens.TokenEntry", null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            # One live reward per member and row, across every plan version.
            models.UniqueConstraint(
                fields=["member", "row_number"], condition=Q(status="granted"), name="row_reward_once"
            )
        ]


class CommissionKind(models.TextChoices):
    REFERRAL = "referral", "Referral"
    BINARY = "binary", "Binary"
    ROW = "row", "Row reward"
    JOINING = "joining", "Joining bonus"
    PAIR = "pair", "Pair income"


class CommissionStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    RELEASED = "released", "Released"
    REVERSED = "reversed", "Reversed"


class Commission(TimeStampedModel):
    """A cash earning and its calculation, linked to the ledger."""

    kind = models.CharField(max_length=10, choices=CommissionKind.choices, db_index=True)
    beneficiary = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="commissions")
    version = models.ForeignKey(PlanVersion, on_delete=models.PROTECT, related_name="commissions")
    order = models.ForeignKey("orders.Order", null=True, blank=True, on_delete=models.PROTECT, related_name="commissions")
    run = models.ForeignKey(CommissionRun, null=True, blank=True, on_delete=models.PROTECT, related_name="commissions")
    match = models.OneToOneField(BinaryMatch, null=True, blank=True, on_delete=models.PROTECT, related_name="commission")
    entitlement = models.OneToOneField(
        RowEntitlement, null=True, blank=True, on_delete=models.PROTECT, related_name="commission"
    )
    pair_settlement = models.OneToOneField(
        "PairSettlement", null=True, blank=True, on_delete=models.PROTECT, related_name="commission"
    )
    source_member = models.ForeignKey(
        "members.Member", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
        help_text="Joining bonus: the member whose activation paid it.",
    )
    level = models.PositiveSmallIntegerField(default=0)
    base_paise = models.BigIntegerField(default=0)
    rate_bps = models.PositiveIntegerField(default=0)
    amount_paise = models.BigIntegerField()
    reversed_paise = models.BigIntegerField(default=0)
    status = models.CharField(max_length=10, choices=CommissionStatus.choices, default=CommissionStatus.PENDING)
    available_at = models.DateTimeField()
    released_at = models.DateTimeField(null=True, blank=True)
    journal_entry = models.OneToOneField("ledger.JournalEntry", on_delete=models.PROTECT, related_name="commission")

    class Meta:
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["beneficiary", "-id"], name="commission_member_idx"),
            models.Index(fields=["available_at"], name="commission_due_idx", condition=Q(status="pending")),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "beneficiary", "level"], condition=Q(kind="referral"), name="referral_commission_once"
            ),
            models.UniqueConstraint(
                fields=["source_member"], condition=Q(kind="joining"), name="joining_bonus_once_per_member"
            ),
            models.CheckConstraint(condition=Q(amount_paise__gt=0), name="commission_positive"),
            models.CheckConstraint(
                condition=Q(reversed_paise__gte=0, reversed_paise__lte=F("amount_paise")),
                name="commission_reversal_range",
            ),
        ]


class CommissionReversal(models.Model):
    commission = models.ForeignKey(Commission, on_delete=models.PROTECT, related_name="reversals")
    reference = models.CharField(max_length=80)
    amount_paise = models.BigIntegerField()
    journal_entry = models.OneToOneField("ledger.JournalEntry", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["commission", "reference"], name="commission_reversal_once")
        ]


class PurchaseActivation(models.Model):
    """The order that activated a member. Orders after it are the member's repurchases."""

    member = models.OneToOneField("members.Member", on_delete=models.PROTECT, related_name="purchase_activation")
    order = models.OneToOneField("orders.Order", on_delete=models.PROTECT, related_name="activated_member")
    net_paise = models.BigIntegerField(help_text="Merchandise value after discounts, without delivery.")
    created_at = models.DateTimeField(auto_now_add=True)


class PairCredit(models.Model):
    """Marks an activated member as counted in the pair counters of every placement ancestor, once."""

    member = models.OneToOneField("members.Member", on_delete=models.PROTECT, related_name="pair_credit")
    created_at = models.DateTimeField(auto_now_add=True)


class PairCounter(models.Model):
    """
    Activated people on each side of a member in one row (``row`` levels below them).
    A row's pairs are the smaller of the two counts.
    """

    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="pair_counters")
    row = models.PositiveSmallIntegerField()
    left = models.PositiveIntegerField(default=0)
    right = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["member_id", "row"]
        constraints = [models.UniqueConstraint(fields=["member", "row"], name="pair_counter_uniq")]

    @property
    def pairs(self) -> int:
        return min(self.left, self.right)


class PairStatus(models.TextChoices):
    OPEN = "open", "Waiting for Monday"
    SETTLED = "settled", "Paid"
    NOT_PAID = "not_paid", "No plan was paying pairs"


class PairSettlement(models.Model):
    """One Monday's payment of pairs to one member. Unique, so a rerun cannot pay twice."""

    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="pair_settlements")
    week_key = models.CharField(max_length=10, help_text="The Monday, as YYYY-MM-DD.")
    pairs = models.PositiveIntegerField()
    amount_paise = models.BigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def monday(self):
        return date.fromisoformat(self.week_key)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(fields=["member", "week_key"], name="pair_one_settlement_per_week"),
            models.CheckConstraint(condition=Q(pairs__gt=0, amount_paise__gt=0), name="pair_settlement_positive"),
        ]


class PairCompletion(models.Model):
    """One completed pair. Only an ``open`` pair with a plan version is ever paid."""

    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="pair_completions")
    row = models.PositiveSmallIntegerField()
    pair_number = models.PositiveIntegerField()
    trigger_member = models.ForeignKey(
        "members.Member", on_delete=models.PROTECT, related_name="+", help_text="Whose activation completed the pair."
    )
    version = models.ForeignKey(PlanVersion, null=True, on_delete=models.PROTECT, related_name="+")
    rate_paise = models.BigIntegerField(default=0)
    status = models.CharField(max_length=8, choices=PairStatus.choices, default=PairStatus.OPEN)
    settlement = models.ForeignKey(PairSettlement, null=True, on_delete=models.PROTECT, related_name="completions")
    completed_at = models.DateTimeField()

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["member", "row", "pair_number"], name="pair_completion_uniq"),
            models.CheckConstraint(
                condition=~Q(status="settled") | Q(settlement__isnull=False), name="pair_settled_has_settlement"
            ),
        ]
        indexes = [
            models.Index(fields=["member", "status"], name="pair_member_status_idx"),
            models.Index(fields=["trigger_member"], name="pair_trigger_idx"),
        ]
