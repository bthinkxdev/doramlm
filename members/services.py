"""Member lifecycle: registration, activation, status, verification and KYC."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from audit import services as audit
from core.crypto import encrypt
from core.db import next_sequence_value
from core.exceptions import BusinessError
from core.services import get_site_settings
from core.uploads import save_private
from core.validators import MOBILE_ERROR, normalize_indian_mobile
from events.services import publish
from ledger import services as ledger
from members.models import KycStatus, KycSubmission, Member, MemberStatus, MemberStatusHistory
from network import services as network
from tokens import services as tokens

User = get_user_model()
EMAIL_VERIFY_SALT = "members.verify-email"
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_IDENTIFIER = re.compile(r"^[A-Z0-9]{4,16}$")


@dataclass(frozen=True)
class Registration:
    full_name: str
    email: str
    mobile: str
    sponsor_code: str
    accept_agreement: bool
    username: str = ""
    password: str = ""
    preference: str = network.Preference.AUTO
    parent_code: str = ""
    side: str = ""


def next_member_id() -> str:
    """
    Prefix from Settings plus a number that is never reused, so a prefix change cannot collide.

    A number an administrator already gave to someone by hand (``change_identifiers``) is skipped.
    """
    prefix = get_site_settings().member_id_prefix
    while True:
        candidate = f"{prefix}{next_sequence_value('members_member_id_seq'):07d}"
        if not Member.objects.filter(member_id=candidate).exists():
            return candidate


def _new_referral_code() -> str:
    for _ in range(10):
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
        if not Member.objects.filter(Q(referral_code=code) | Q(member_id=code)).exists():
            return code
    raise BusinessError("Could not generate a referral code. Please try again.")


def find_by_code(code: str) -> Member | None:
    """Look a member up by referral code or member id."""
    code = (code or "").strip().upper()
    if not code:
        return None
    return (
        Member.objects.filter(referral_code=code).first()
        or Member.objects.filter(member_id=code).first()
    )


def _validate_identity(data: Registration, existing_user) -> tuple[str, str, dict]:
    errors: dict[str, str] = {}
    email = data.email.strip().lower()
    try:
        validate_email(email)
    except ValidationError:
        errors["email"] = "Enter a valid email address."
    mobile = normalize_indian_mobile(data.mobile)
    if not mobile:
        errors["mobile"] = MOBILE_ERROR
    if len(data.full_name.strip()) < 2:
        errors["full_name"] = "Enter your full name."
    if not data.accept_agreement:
        errors["accept_agreement"] = "You must accept the member agreement."
    if "email" not in errors and Member.objects.filter(email__iexact=email).exists():
        errors["email"] = "A member with this email already exists."
    if mobile and Member.objects.filter(mobile=mobile).exists():
        errors["mobile"] = "A member with this mobile number already exists."
    if existing_user is None:
        username = data.username.strip()
        try:
            UnicodeUsernameValidator()(username)
        except ValidationError:
            errors["username"] = "Use letters, numbers and @ . + - _ only."
        if len(username) < 4:
            errors["username"] = "Choose a username of at least 4 characters."
        elif User.objects.filter(username__iexact=username).exists():
            errors["username"] = "That username is taken."
        if "email" not in errors and User.objects.filter(email__iexact=email).exists():
            errors["email"] = "An account with this email exists. Sign in, then join from your account."
        try:
            validate_password(data.password, User(username=username, email=email, first_name=data.full_name))
        except ValidationError as exc:
            errors["password"] = " ".join(exc.messages)
    return email, mobile, errors


class RegistrationError(BusinessError):
    code = "registration_invalid"

    def __init__(self, errors: dict[str, str]):
        super().__init__(" ".join(errors.values()))
        self.errors = errors


@transaction.atomic
def register_member(
    data: Registration,
    *,
    existing_user=None,
    registered_by: Member | None = None,
    actor=None,
    request=None,
) -> Member:
    """
    Create account, member, sponsor link, binary placement and both wallets, or nothing.

    ``existing_user`` upgrades a signed-in retail customer; their email is then the account's.
    """
    if existing_user is not None:
        if existing_user.is_staff or existing_user.is_superuser:
            raise BusinessError("Staff accounts cannot join the network.", code="staff_account")
        if Member.objects.filter(user=existing_user).exists():
            raise BusinessError("This account is already a member.", code="already_member")
    email, mobile, errors = _validate_identity(data, existing_user)
    sponsor = find_by_code(data.sponsor_code)
    if sponsor is None or sponsor.status != MemberStatus.ACTIVE:
        errors["sponsor_code"] = "Enter the referral code of an active member."
    if registered_by is not None and registered_by.status != MemberStatus.ACTIVE:
        raise BusinessError("Your account must be in good standing to add members.", code="not_allowed")
    parent = None
    if "sponsor_code" not in errors:
        # A member may only add people they sponsor, or that someone in their own team sponsors.
        if registered_by is not None and not network.is_within_binary_subtree(registered_by, sponsor):
            errors["sponsor_code"] = "You can only add people referred by you or by someone in your team."
        elif data.parent_code:
            parent = find_by_code(data.parent_code)
            if parent is None or not network.is_within_binary_subtree(sponsor, parent):
                errors["parent_code"] = "The placement member must be in the sponsor's binary team."
            elif registered_by is not None and not network.is_within_binary_subtree(registered_by, parent):
                errors["parent_code"] = "You can only place someone inside your own team."
    if errors:
        raise RegistrationError(errors)

    from compensation.selectors import active_version

    version = active_version()
    try:
        user = existing_user
        if user is None:
            first, _, last = data.full_name.strip().partition(" ")
            user = User.objects.create_user(
                username=data.username.strip(),
                email=email,
                password=data.password,
                first_name=first[:150],
                last_name=last[:150],
            )
        member = Member.objects.create(
            user=user,
            member_id=next_member_id(),
            referral_code=_new_referral_code(),
            full_name=data.full_name.strip(),
            email=email,
            mobile=mobile,
            registered_by=registered_by,
            plan_version_at_registration=version,
            agreement_version=settings.MEMBER_AGREEMENT_VERSION,
            agreement_accepted_at=timezone.now(),
        )
    except IntegrityError as exc:
        raise BusinessError(
            "Those details were just registered by someone else.", code="duplicate_identity"
        ) from exc

    network.create_sponsor_link(member, sponsor)
    if parent is not None:
        try:
            side = network.resolve_slot(parent, data.side)
        except network.PlacementTaken:
            raise  # a taken position keeps its own error (409): another request got there first
        except BusinessError as exc:
            field = "side" if exc.code in ("choose_side", "invalid_side") else "parent_code"
            raise RegistrationError({field: exc.message}) from exc
        network.place_member(member, parent, side, mode="manual", actor=actor)
    else:
        strategy = version.placement_strategy if version else network.Strategy.BALANCED
        network.auto_place(member, sponsor, preference=data.preference, strategy=strategy, actor=actor)

    ledger.ensure_member_accounts(member)
    tokens.ensure_account(member)
    audit.record(
        action="member.registered",
        actor=actor,
        entity=member,
        after={"member_id": member.member_id, "sponsor": sponsor.member_id},
        request=request,
    )
    publish("member.registered", {"member_id": member.pk}, dedupe_key=f"registered:{member.pk}")
    return member


@transaction.atomic
def bootstrap_root(*, user, full_name: str, mobile: str) -> Member:
    """Create the single root member for the Super Admin."""
    if Member.objects.filter(is_root=True).exists():
        raise BusinessError("The root member already exists.", code="root_exists")
    if not user.is_superuser:
        raise BusinessError("The root member must be the Super Admin.", code="not_superuser")
    normalized = normalize_indian_mobile(mobile)
    if not normalized:
        raise BusinessError(MOBILE_ERROR)
    member = Member.objects.create(
        user=user,
        member_id=next_member_id(),
        referral_code=_new_referral_code(),
        full_name=full_name,
        email=(user.email or f"{user.username}@invalid.local").lower(),
        mobile=normalized,
        is_root=True,
        activated_at=timezone.now(),
        email_verified_at=timezone.now(),
        agreement_version=settings.MEMBER_AGREEMENT_VERSION,
        agreement_accepted_at=timezone.now(),
    )
    network.create_root(member, actor=user)
    ledger.ensure_member_accounts(member)
    tokens.ensure_account(member)
    audit.record(action="member.root_created", actor=user, entity=member)
    return member


def _history(member, field: str, old, new, reason: str, actor) -> None:
    MemberStatusHistory.objects.create(
        member=member, field=field, from_value=str(old or ""), to_value=str(new or ""), reason=reason, changed_by=actor
    )


@transaction.atomic
def activate(member: Member, *, reason: str, actor=None, request=None) -> Member:
    """Mark a member activated. Safe to call repeatedly."""
    locked = Member.objects.select_for_update().get(pk=member.pk)
    if locked.activated_at:
        return locked
    locked.activated_at = timezone.now()
    locked.save(update_fields=["activated_at", "updated_at"])
    _history(locked, "activation", "", "activated", reason, actor)
    audit.record(action="member.activated", actor=actor, entity=locked, reason=reason, request=request)
    publish("member.eligibility_changed", {"member_id": locked.pk}, dedupe_key=f"activated:{locked.pk}")
    return locked


@transaction.atomic
def set_status(member: Member, status: str, *, reason: str, actor, request=None) -> Member:
    if status not in MemberStatus.values:
        raise BusinessError("Unknown status.")
    if not reason.strip():
        raise BusinessError("A reason is required.", code="reason_required")
    locked = Member.objects.select_for_update().get(pk=member.pk)
    if locked.status == status:
        return locked
    if locked.is_root:
        raise BusinessError("The root member's status cannot be changed.")
    if locked.status == MemberStatus.TERMINATED:
        raise BusinessError("A terminated membership cannot be reopened.")
    old = locked.status
    locked.status = status
    locked.save(update_fields=["status", "updated_at"])
    _history(locked, "status", old, status, reason, actor)
    audit.record(
        action="member.status_changed",
        actor=actor,
        entity=locked,
        before={"status": old},
        after={"status": status},
        reason=reason,
        request=request,
    )
    publish(
        "member.eligibility_changed",
        {"member_id": locked.pk},
        dedupe_key=f"status:{locked.pk}:{status}:{timezone.now().timestamp()}",
    )
    return locked


@transaction.atomic
def update_profile(member: Member, *, full_name: str, email: str, mobile: str, username: str, reason: str, actor, request=None) -> Member:
    """
    An administrator corrects a member's name, contact details or sign-in name.

    A reason is required and what changed is saved in the audit trail in the same transaction. The member
    ID, referral code, sponsor, placement and every money record are untouched. A changed email or mobile
    number is no longer verified, because the member proved the old one.
    """
    if not (reason or "").strip():
        raise BusinessError("A reason is required.", code="reason_required")
    locked = Member.objects.select_for_update().select_related("user").get(pk=member.pk)
    user = locked.user
    full_name = (full_name or "").strip()
    email = (email or "").strip().lower()
    username = (username or "").strip()
    new_mobile = normalize_indian_mobile(mobile or "")
    errors: dict[str, str] = {}
    if len(full_name) < 2:
        errors["full_name"] = "Enter the full name."
    try:
        validate_email(email)
    except ValidationError:
        errors["email"] = "Enter a valid email address."
    if not new_mobile:
        errors["mobile"] = MOBILE_ERROR
    try:
        UnicodeUsernameValidator()(username)
    except ValidationError:
        errors["username"] = "Use letters, numbers and @ . + - _ only."
    if len(username) < 4:
        errors["username"] = "A username needs at least 4 characters."
    if "email" not in errors:
        if Member.objects.filter(email__iexact=email).exclude(pk=locked.pk).exists():
            errors["email"] = "Another member already has this email."
        elif User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists():
            errors["email"] = "Another account already has this email."
    if new_mobile and Member.objects.filter(mobile=new_mobile).exclude(pk=locked.pk).exists():
        errors["mobile"] = "Another member already has this mobile number."
    if "username" not in errors and User.objects.filter(username__iexact=username).exclude(pk=user.pk).exists():
        errors["username"] = "That username is taken."
    if errors:
        raise RegistrationError(errors)

    before = {"full_name": locked.full_name, "email": locked.email, "mobile": locked.mobile, "username": user.username}
    after = {"full_name": full_name, "email": email, "mobile": new_mobile, "username": username}
    changed = {key for key in after if after[key] != before[key]}
    if not changed:
        raise BusinessError("Nothing was changed.", code="no_change")

    first, _, last = full_name.partition(" ")
    locked.full_name, locked.email, locked.mobile = full_name, email, new_mobile
    fields = ["full_name", "email", "mobile", "updated_at"]
    if "email" in changed and locked.email_verified_at:
        locked.email_verified_at = None
        fields.append("email_verified_at")
    if "mobile" in changed and locked.mobile_verified_at:
        locked.mobile_verified_at = None
        fields.append("mobile_verified_at")
    try:
        locked.save(update_fields=fields)
        user.username, user.email, user.first_name, user.last_name = username, email, first[:150], last[:150]
        user.save(update_fields=["username", "email", "first_name", "last_name"])
    except IntegrityError as exc:
        raise BusinessError("Those details were just taken by someone else.", code="duplicate_identity") from exc
    audit.record(
        action="member.profile_edited",
        actor=actor,
        entity=locked,
        before={key: before[key] for key in changed},
        after={**{key: after[key] for key in changed}, **({"email_verified": False} if "email" in changed else {}), **({"mobile_verified": False} if "mobile" in changed else {})},
        reason=reason.strip(),
        request=request,
    )
    return locked


def _require_unlocked(what: str) -> None:
    if not settings.COMPENSATION_UNLOCKED_FOR_TESTING:
        raise BusinessError(f"{what} can be changed only on a development or demonstration site.", code="locked")


@transaction.atomic
def change_identifiers(member: Member, *, member_id: str, referral_code: str, reason: str, actor, request=None) -> Member:
    """
    Development and demonstration sites only: give a member a different member ID or referral code.

    A reason is required. Each change is written to the member's status history and to the hash-chained
    audit log in the same transaction. Both values must be 4 to 16 letters or digits and must not be used
    by anyone else, as a member ID or as a referral code, because a code is looked up as either.
    Income already paid keeps the old ID in its description; nothing else refers to it by value.
    """
    _require_unlocked("A member ID or referral code")
    if not (reason or "").strip():
        raise BusinessError("A reason is required.", code="reason_required")
    locked = Member.objects.select_for_update().get(pk=member.pk)
    wanted = {"member_id": (member_id or "").strip().upper(), "referral_code": (referral_code or "").strip().upper()}
    changed = {field: value for field, value in wanted.items() if value != getattr(locked, field)}
    errors: dict[str, str] = {}
    for field, value in changed.items():
        if not _IDENTIFIER.match(value):
            errors[field] = "Use 4 to 16 letters and numbers only."
        elif Member.objects.exclude(pk=locked.pk).filter(Q(member_id=value) | Q(referral_code=value)).exists():
            errors[field] = "Another member already uses this value as a member ID or referral code."
    if errors:
        raise RegistrationError(errors)
    if not changed:
        raise BusinessError("Nothing was changed.", code="no_change")
    before = {field: getattr(locked, field) for field in changed}
    for field, value in changed.items():
        setattr(locked, field, value)
    try:
        locked.save(update_fields=[*changed, "updated_at"])
    except IntegrityError as exc:
        raise BusinessError("That value was just taken by someone else.", code="duplicate_identity") from exc
    for field, value in changed.items():
        _history(locked, field, before[field], value, reason.strip(), actor)
    audit.record(action="member.identifiers_changed", actor=actor, entity=locked, before=before, after=changed, reason=reason.strip(), request=request)
    return locked


@transaction.atomic
def change_sponsor(member: Member, new_sponsor: Member, *, reason: str, actor, request=None) -> Member:
    """
    Development and demonstration sites only: change who referred a member.

    Everyone the member referred moves with them, so referral levels follow at once. The binary placement
    does not change. Income already paid stays where it was paid and is never taken back; the joining
    bonus is paid once per member, so a member who has already triggered it does not trigger it again.
    From now on, income is worked out from the new sponsor line.
    """
    _require_unlocked("A member's sponsor")
    if not (reason or "").strip():
        raise BusinessError("A reason is required.", code="reason_required")
    if new_sponsor.status != MemberStatus.ACTIVE:
        raise BusinessError("The new sponsor's account is not active.", code="invalid_sponsor")
    locked = Member.objects.select_for_update().get(pk=member.pk)
    result = network.move_sponsor_branch(locked, new_sponsor)
    old_sponsor = Member.objects.get(pk=result["old_sponsor_id"])
    _history(locked, "sponsor", old_sponsor.member_id, new_sponsor.member_id, reason.strip(), actor)
    audit.record(
        action="member.sponsor_changed",
        actor=actor,
        entity=locked,
        before={"referred_by": old_sponsor.member_id, "path": result["old_path"]},
        after={"referred_by": new_sponsor.member_id, "path": result["new_path"], "moved": result["moved"]},
        reason=reason.strip(),
        request=request,
    )
    return locked


@transaction.atomic
def change_photo(member: Member, upload, *, reason: str, actor, request=None) -> Member:
    """An administrator replaces a member's picture (or, with ``upload=None``, removes it)."""
    from members import photos

    if not (reason or "").strip():
        raise BusinessError("A reason is required.", code="reason_required")
    locked = Member.objects.select_for_update().get(pk=member.pk)
    had_photo = bool(locked.photo)
    if upload is None:
        if not had_photo:
            raise BusinessError("This member has no photo.", code="no_change")
        photos.remove_photo(locked)
    else:
        photos.set_photo(locked, upload)
    audit.record(
        action="member.photo_changed" if upload is not None else "member.photo_removed",
        actor=actor,
        entity=locked,
        before={"has_photo": had_photo},
        after={"has_photo": upload is not None},
        reason=reason.strip(),
        request=request,
    )
    return locked


def email_verification_token(member: Member) -> str:
    return signing.dumps({"m": member.pk, "e": member.email}, salt=EMAIL_VERIFY_SALT)


@transaction.atomic
def verify_email(token: str) -> Member:
    try:
        data = signing.loads(token, salt=EMAIL_VERIFY_SALT, max_age=60 * 60 * 48)
    except signing.BadSignature as exc:
        raise BusinessError("This verification link is invalid or has expired.") from exc
    member = Member.objects.select_for_update().filter(pk=data["m"], email=data["e"]).first()
    if member is None:
        raise BusinessError("This verification link is no longer valid.")
    if not member.email_verified_at:
        member.email_verified_at = timezone.now()
        member.save(update_fields=["email_verified_at", "updated_at"])
        _history(member, "email", "", "verified", "Email link confirmed", member.user)
    return member


@transaction.atomic
def submit_kyc(member: Member, *, document_type: str, number: str, document, request=None) -> KycSubmission:
    locked = Member.objects.select_for_update().get(pk=member.pk)
    if locked.kyc_status == KycStatus.VERIFIED:
        raise BusinessError("Your identity is already verified.")
    if locked.kyc_status == KycStatus.PENDING:
        raise BusinessError("Your documents are already under review.")
    cleaned = "".join(number.split()).upper()
    if not 6 <= len(cleaned) <= 20 or not cleaned.replace("X", "").replace("-", "").isalnum():
        raise BusinessError("Enter a valid document number.")
    if document_type == "aadhaar":
        # Only the last four digits are kept: storing full Aadhaar numbers is restricted by law.
        cleaned = "XXXXXXXX" + cleaned[-4:]
    try:
        path = save_private(document, "kyc")
    except ValidationError as exc:
        raise BusinessError(" ".join(exc.messages), code="invalid_document") from exc
    submission = KycSubmission(
        member=locked, document_type=document_type, number_encrypted=encrypt(cleaned), number_last4=cleaned[-4:]
    )
    submission.document.name = path
    submission.full_clean(exclude=["document"])
    submission.save()
    locked.kyc_status = KycStatus.PENDING
    locked.save(update_fields=["kyc_status", "updated_at"])
    _history(locked, "kyc", "", KycStatus.PENDING, "Documents submitted", locked.user)
    audit.record(action="kyc.submitted", actor=locked.user, entity=submission, request=request)
    return submission


@transaction.atomic
def review_kyc(submission: KycSubmission, *, approve: bool, actor, reason: str = "", request=None) -> KycSubmission:
    locked = KycSubmission.objects.select_for_update().get(pk=submission.pk)
    if locked.status != KycStatus.PENDING:
        raise BusinessError("This submission has already been reviewed.", code="already_reviewed")
    if locked.member.user_id == actor.pk:
        raise BusinessError("You cannot review your own documents.")
    if not approve and not reason.strip():
        raise BusinessError("Give the member a reason for rejection.", code="reason_required")
    locked.status = KycStatus.VERIFIED if approve else KycStatus.REJECTED
    locked.reviewed_by = actor
    locked.reviewed_at = timezone.now()
    locked.rejection_reason = "" if approve else reason.strip()
    locked.save(update_fields=["status", "reviewed_by", "reviewed_at", "rejection_reason", "updated_at"])
    member = Member.objects.select_for_update().get(pk=locked.member_id)
    old = member.kyc_status
    member.kyc_status = locked.status
    member.save(update_fields=["kyc_status", "updated_at"])
    _history(member, "kyc", old, member.kyc_status, reason, actor)
    audit.record(
        action="kyc.approved" if approve else "kyc.rejected",
        actor=actor,
        entity=locked,
        reason=reason,
        request=request,
    )
    publish("member.eligibility_changed", {"member_id": member.pk}, dedupe_key=f"kyc:{locked.pk}:{locked.status}")
    return locked
