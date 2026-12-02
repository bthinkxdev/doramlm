"""Network participants. A retail customer is never a member unless they join explicitly."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from core.models import TimeStampedModel
from core.uploads import private_storage


class MemberStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    SUSPENDED = "suspended", "Suspended"
    TERMINATED = "terminated", "Terminated"


class KycStatus(models.TextChoices):
    NOT_SUBMITTED = "not_submitted", "Not submitted"
    PENDING = "pending", "Under review"
    VERIFIED = "verified", "Verified"
    REJECTED = "rejected", "Rejected"


class Member(TimeStampedModel):
    """
    ``status`` controls access; ``activated_at`` records business activation. They are separate:
    an account can exist and be in good standing without being activated.
    """

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="member")
    member_id = models.CharField(max_length=16, unique=True)
    referral_code = models.CharField(max_length=16, unique=True)
    full_name = models.CharField(max_length=150)
    email = models.EmailField()
    mobile = models.CharField(max_length=15)
    photo = models.ImageField(upload_to="members/photos/", blank=True, help_text="Profile picture shown in the network.")
    status = models.CharField(max_length=12, choices=MemberStatus.choices, default=MemberStatus.ACTIVE, db_index=True)
    is_root = models.BooleanField(default=False)
    activated_at = models.DateTimeField(null=True, blank=True, db_index=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    mobile_verified_at = models.DateTimeField(null=True, blank=True)
    kyc_status = models.CharField(max_length=14, choices=KycStatus.choices, default=KycStatus.NOT_SUBMITTED)
    registered_by = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="registrations")
    plan_version_at_registration = models.ForeignKey(
        "compensation.PlanVersion", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    agreement_version = models.CharField(max_length=40, blank=True)
    agreement_accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(Lower("email"), name="member_email_ci_uniq"),
            models.UniqueConstraint(fields=["mobile"], name="member_mobile_uniq"),
            models.UniqueConstraint(fields=["is_root"], condition=Q(is_root=True), name="member_single_root"),
        ]

    def __str__(self) -> str:
        return f"{self.member_id} {self.full_name}"

    @property
    def is_activated(self) -> bool:
        return self.activated_at is not None


class MemberStatusHistory(models.Model):
    member = models.ForeignKey(Member, on_delete=models.PROTECT, related_name="status_history")
    field = models.CharField(max_length=20)
    from_value = models.CharField(max_length=40, blank=True)
    to_value = models.CharField(max_length=40, blank=True)
    reason = models.TextField(blank=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]


class KycDocumentType(models.TextChoices):
    PAN = "pan", "PAN card"
    AADHAAR = "aadhaar", "Aadhaar (masked copy)"
    PASSPORT = "passport", "Passport"
    VOTER_ID = "voter_id", "Voter ID"
    DRIVING_LICENCE = "driving_licence", "Driving licence"


class KycSubmission(TimeStampedModel):
    member = models.ForeignKey(Member, on_delete=models.PROTECT, related_name="kyc_submissions")
    document_type = models.CharField(max_length=20, choices=KycDocumentType.choices)
    number_encrypted = models.TextField()
    number_last4 = models.CharField(max_length=4)
    document = models.FileField(storage=private_storage, upload_to="kyc/", max_length=200)
    status = models.CharField(max_length=14, choices=KycStatus.choices, default=KycStatus.PENDING, db_index=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["member"], condition=Q(status="pending"), name="kyc_one_pending_per_member"
            )
        ]
