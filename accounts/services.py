"""Write operations and business rules for the accounts app."""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any, Optional

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.core import signing
from core.branding import brand_name
from core.caching import guard_cache as cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.exceptions import (
    GoogleAuthError,
    OTPAlreadyUsedError,
    OTPExpiredError,
    OTPMaxAttemptsError,
    OTPMismatchError,
    OTPRateLimitError,
    OTPVerificationError,
)
from accounts.models import (
    Address,
    CustomerProfile,
    OTPRequest,
    SavedPaymentMethod,
    EmailOTPRequest,
)
from core.exceptions import BusinessError
from core.selectors import get_default_currency

UserModel = get_user_model()

GUEST_CHECKOUT_SALT = "accounts.guest-checkout"
OTP_RATE_LIMIT_KEY = "accounts:otp_rate:{phone}"
OTP_RATE_LIMIT_MAX = 3
OTP_RATE_LIMIT_WINDOW = 600
LOGIN_RATE_LIMIT_KEY = "accounts:login_rate:{identifier}"
LOGIN_RATE_LIMIT_MAX = 10
LOGIN_RATE_LIMIT_WINDOW = 600


def _normalize_phone(phone: str) -> str:
    """Strip whitespace from a phone number."""
    return phone.strip()


def _otp_rate_limit_key(phone: str) -> str:
    return OTP_RATE_LIMIT_KEY.format(phone=_normalize_phone(phone))


def _check_otp_rate_limit(*, phone: str) -> None:
    """Raise OTPRateLimitError if the phone has exceeded the OTP request quota."""
    key = _otp_rate_limit_key(phone)
    count = cache.get(key, 0)
    if count >= OTP_RATE_LIMIT_MAX:
        raise OTPRateLimitError(
            f"Maximum {OTP_RATE_LIMIT_MAX} OTP requests per 10 minutes exceeded."
        )


def _increment_otp_rate_limit(*, phone: str) -> None:
    """Increment the Redis-backed OTP request counter for a phone number."""
    key = _otp_rate_limit_key(phone)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=OTP_RATE_LIMIT_WINDOW)


def _login_rate_limit_key(*, identifier: str) -> str:
    return LOGIN_RATE_LIMIT_KEY.format(identifier=identifier.strip().lower())


def _check_login_rate_limit(*, identifier: str) -> None:
    """Raise OTPRateLimitError when login attempts exceed quota (reused exception type)."""
    key = _login_rate_limit_key(identifier=identifier)
    count = cache.get(key, 0)
    if count >= LOGIN_RATE_LIMIT_MAX:
        raise OTPRateLimitError(
            f"Maximum {LOGIN_RATE_LIMIT_MAX} login attempts per 10 minutes exceeded."
        )


def _increment_login_rate_limit(*, identifier: str) -> None:
    key = _login_rate_limit_key(identifier=identifier)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=LOGIN_RATE_LIMIT_WINDOW)


def _generate_otp_code() -> str:
    """Return a cryptographically secure 6-digit OTP."""
    return f"{secrets.randbelow(1_000_000):06d}"


def _get_active_otp(*, phone: str, purpose: str) -> Optional[OTPRequest]:
    """Return the latest unused OTP request for a phone and purpose."""
    return (
        OTPRequest.objects.filter(
            phone=_normalize_phone(phone),
            purpose=purpose,
            is_used=False,
        )
        .order_by("-created_at")
        .first()
    )


@transaction.atomic
def request_otp(*, phone: str, purpose: str) -> OTPRequest:
    """
    Create a hashed OTP request and dispatch an async SMS via Celery.

    Rate-limited to 3 requests per phone per 10 minutes via Redis (not DB).
    Params:
        phone: Target phone number.
        purpose: OTPPurpose value (login, signup, password_reset).
    Returns:
        Created OTPRequest instance (plaintext OTP is only sent via SMS).
    Raises:
        OTPRateLimitError: When the Redis rate limit is exceeded.
    """
    from accounts.tasks import send_otp_sms

    normalized_phone = _normalize_phone(phone)
    _check_otp_rate_limit(phone=normalized_phone)
    _increment_otp_rate_limit(phone=normalized_phone)

    otp_code = _generate_otp_code()
    expires_at = timezone.now() + timedelta(seconds=settings.ACCOUNTS_OTP_EXPIRY_SECONDS)

    otp_request = OTPRequest.objects.create(
        phone=normalized_phone,
        otp_hash=make_password(otp_code),
        purpose=purpose,
        expires_at=expires_at,
    )

    send_otp_sms.delay(phone=normalized_phone, otp_code=otp_code)
    return otp_request


def verify_otp(*, phone: str, otp_code: str, purpose: str) -> OTPRequest:
    """
    Validate an OTP and mark it as used on success.

    The row is locked while counting, so parallel guesses cannot exceed the attempt limit.

    Params:
        phone: Phone number the OTP was sent to.
        otp_code: Plaintext OTP submitted by the user.
        purpose: OTPPurpose value.
    Returns:
        The verified OTPRequest instance.
    Raises:
        OTPExpiredError: OTP past expiry.
        OTPAlreadyUsedError: OTP already consumed.
        OTPMaxAttemptsError: Too many failed attempts.
        OTPMismatchError: Code does not match hash.
    """
    max_attempts = settings.ACCOUNTS_OTP_MAX_ATTEMPTS
    too_many = f"Maximum {max_attempts} verification attempts exceeded."
    with transaction.atomic():
        otp_request = (
            OTPRequest.objects.select_for_update()
            .filter(phone=_normalize_phone(phone), purpose=purpose)
            .order_by("-created_at", "-id")
            .first()
        )
        if otp_request is None:
            error = OTPMismatchError("No active OTP found for this phone and purpose.")
        elif otp_request.is_used:
            error = OTPAlreadyUsedError("This OTP has already been used.")
        elif timezone.now() > otp_request.expires_at:
            error = OTPExpiredError("This OTP has expired.")
        elif otp_request.attempt_count >= max_attempts:
            error = OTPMaxAttemptsError(too_many)
        elif not check_password(otp_code, otp_request.otp_hash):
            otp_request.attempt_count += 1
            otp_request.save(update_fields=["attempt_count", "updated_at"])
            error = (
                OTPMaxAttemptsError(too_many)
                if otp_request.attempt_count >= max_attempts
                else OTPMismatchError("The OTP code is incorrect.")
            )
        else:
            error = None
            otp_request.is_used = True
            otp_request.save(update_fields=["is_used", "updated_at"])
    if error:  # raised outside the transaction so the attempt count is kept
        raise error
    return otp_request


@transaction.atomic
def register_customer_email(*, email: str, password: str, name: str) -> CustomerProfile:
    """
    Register a new retail customer with email and password.

    An existing account is never claimed or modified here: whoever types an email address has not
    proved they own it. Such customers sign in with an emailed code or reset their password.
    """
    currency = get_default_currency()
    if currency is None:
        raise ValueError("No default currency configured.")

    first_name, _, last_name = name.strip().partition(" ")
    normalized_email = email.strip().lower()
    if UserModel.objects.filter(
        Q(email__iexact=normalized_email) | Q(username__iexact=normalized_email)
    ).exists():
        raise ValueError("Email is already registered. Sign in with an emailed code or reset your password.")
    user = UserModel.objects.create_user(
        username=normalized_email,
        email=normalized_email,
        password=password,
        first_name=first_name,
        last_name=last_name,
    )
    return CustomerProfile.objects.create(user=user, preferred_currency=currency)


def ensure_customer_profile_for_user(*, user: User) -> CustomerProfile:
    """
    Return or create a CustomerProfile for any authenticated user.

    Used when corporate users place retail orders via the shared checkout path.
    """
    profile = getattr(user, "customer_profile", None)
    if profile is not None:
        return profile
    currency = get_default_currency()
    if currency is None:
        raise ValueError("No default currency configured.")

    return CustomerProfile.objects.create(user=user, preferred_currency=currency, phone="")


def authenticate_email(*, email: str, password: str) -> Optional[User]:
    """
    Authenticate a user by email and password.

    Params:
        email: Registered email address.
        password: Raw password.
    Returns:
        User instance on success, None on failure.
    """
    user = authenticate(username=email, password=password)
    return user


@transaction.atomic
def authenticate_google(*, google_id_token: str) -> CustomerProfile:
    """
    Verify a Google ID token and return or create the customer profile.

    Params:
        google_id_token: Google Sign-In JWT from the client.
    Returns:
        CustomerProfile for the authenticated Google user.
    Raises:
        GoogleAuthError: Token verification failed.
    """
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    try:
        id_info = id_token.verify_oauth2_token(
            google_id_token,
            google_requests.Request(),
            settings.GOOGLE_CLIENT_ID,
        )
    except Exception as exc:
        raise GoogleAuthError("Invalid Google ID token.") from exc

    email = (id_info.get("email") or "").strip().lower()
    if not email or not id_info.get("email_verified"):
        raise GoogleAuthError("Google account has no verified email address.")

    given_name = id_info.get("given_name", "")
    family_name = id_info.get("family_name", "")

    user, created = UserModel.objects.get_or_create(
        username=email,
        defaults={
            "email": email,
            "first_name": given_name,
            "last_name": family_name,
        },
    )
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    else:
        _refuse_privileged(user)

    profile, profile_created = CustomerProfile.objects.get_or_create(
        user=user,
        defaults={"preferred_currency": get_default_currency()},
    )
    if profile_created and profile.preferred_currency is None:
        profile.preferred_currency = get_default_currency()
        profile.save(update_fields=["preferred_currency", "updated_at"])

    return profile


def create_guest_checkout_token(*, cart_id: str) -> str:
    """
    Create a stateless signed token for guest checkout — no DB row required.

    Params:
        cart_id: Opaque cart session identifier.
    Returns:
        Signed token string.
    """
    return signing.dumps({"cart_id": cart_id}, salt=GUEST_CHECKOUT_SALT)


def verify_guest_checkout_token(*, token: str) -> dict[str, Any]:
    """
      Verify and decode a guest checkout token.

      Params:
          token: Signed token from create_guest_checkout_token.
      Returns:
          Decoded payload dict.
    Raises:
          signing.BadSignature: When the token is invalid or tampered.
    """
    return signing.loads(
        token, salt=GUEST_CHECKOUT_SALT, max_age=settings.ACCOUNTS_GUEST_TOKEN_MAX_AGE
    )


@transaction.atomic
def set_default_address(*, customer_profile: CustomerProfile, address_id: int) -> Address:
    """
    Atomically set one address as the customer's default.

    Uses select_for_update to prevent concurrent calls leaving two defaults.
    Params:
        customer_profile: Owner profile.
        address_id: Primary key of the address to promote.
    Returns:
        Updated Address instance.
    """
    addresses = Address.objects.select_for_update().filter(customer_profile=customer_profile)
    address = addresses.get(pk=address_id)
    addresses.exclude(pk=address_id).update(is_default=False)
    address.is_default = True
    address.save(update_fields=["is_default", "updated_at"])
    customer_profile.default_address = address
    customer_profile.save(update_fields=["default_address", "updated_at"])
    return address


@transaction.atomic
def update_address(
    *,
    customer_profile: CustomerProfile,
    address_id: int,
    label: str,
    line1: str,
    line2: str,
    city: str,
    state: str = "",
    pincode: str = "",
    is_default: bool = False,
) -> Address:
    """
    Update an existing address and optionally promote it to default.

    Params:
        customer_profile: Owner profile.
        address_id: Primary key of the address to update.
        label: Address label.
        line1: Primary address line.
        line2: Secondary address line.
        city: City name.
        state: State or province.
        pincode: Postal or PIN code.
        is_default: When True, demotes other defaults atomically.
    Returns:
        Updated Address instance.
    """
    address = Address.objects.get(pk=address_id, customer_profile=customer_profile)
    address.label = label
    address.line1 = line1
    address.line2 = line2
    address.city = city
    address.state = state
    address.pincode = pincode
    address.save(update_fields=["label", "line1", "line2", "city", "state", "pincode", "updated_at"])
    if is_default:
        return set_default_address(customer_profile=customer_profile, address_id=address.pk)
    return address


@transaction.atomic
def create_address(
    *,
    customer_profile: CustomerProfile,
    label: str,
    line1: str,
    line2: str,
    city: str,
    state: str = "",
    pincode: str = "",
    is_default: bool = False,
) -> Address:
    """
    Create a new address for a customer, optionally setting it as default.

    Params:
        customer_profile: Owner profile.
        label: Address label.
        line1: Primary address line.
        line2: Secondary address line.
        city: City name.
        state: State or province.
        pincode: Postal or PIN code.
        is_default: When True, demotes other defaults atomically.
    Returns:
        Created Address instance.
    """
    address = Address.objects.create(
        customer_profile=customer_profile,
        label=label,
        line1=line1,
        line2=line2,
        city=city,
        state=state,
        pincode=pincode,
        is_default=False,
    )
    if is_default:
        return set_default_address(customer_profile=customer_profile, address_id=address.pk)
    return address


@transaction.atomic
def delete_address(*, customer_profile: CustomerProfile, address_id: int) -> None:
    """
    Delete an address and clear profile.default_address if it pointed here.

    Params:
        customer_profile: Owner profile.
        address_id: Primary key of the address to remove.
    """
    address = Address.objects.get(pk=address_id, customer_profile=customer_profile)
    if customer_profile.default_address_id == address.pk:
        customer_profile.default_address = None
        customer_profile.save(update_fields=["default_address", "updated_at"])
    address.delete()


@transaction.atomic
def delete_saved_payment_method(
    *, customer_profile: CustomerProfile, payment_method_id: int
) -> None:
    """
    Delete a saved payment method (token only — no raw card data).

    Params:
        customer_profile: Owner profile.
        payment_method_id: Primary key of the saved method.
    """
    SavedPaymentMethod.objects.filter(
        pk=payment_method_id,
        customer_profile=customer_profile,
    ).delete()


def _refuse_privileged(user) -> None:
    from accounts.security import requires_password_login

    if not user.is_active or requires_password_login(user):
        raise BusinessError("This account signs in with its password.", code="password_required")


@transaction.atomic
def login_or_create_customer_by_phone(*, phone: str) -> CustomerProfile:
    """Find (only by a previously verified number) or create the customer after phone OTP."""
    normalized_phone = _normalize_phone(phone)
    profile = (
        CustomerProfile.objects.filter(phone=normalized_phone, phone_verified=True).select_related("user").first()
    )
    if profile is not None:
        _refuse_privileged(profile.user)
        return profile

    currency = get_default_currency()
    user = UserModel(username=f"phone-{secrets.token_hex(8)}", email="")
    user.set_unusable_password()
    user.save()
    return CustomerProfile.objects.create(
        user=user, phone=normalized_phone, phone_verified=True, preferred_currency=currency
    )


def _generate_email_otp_code() -> str:
    """Return a cryptographically secure 6-digit code."""
    return f"{secrets.randbelow(1_000_000):06d}"


@transaction.atomic
def request_email_otp(*, email: str, purpose: str) -> Optional[EmailOTPRequest]:
    """
    Email a fresh code, replacing any earlier one. Only a hash is stored.

    Staff and member accounts get a notice instead of a code; the caller cannot tell the
    difference, so the response does not reveal which addresses are privileged.
    """
    from accounts.forms import validate_real_email_domain
    from accounts.security import record_attempt, requires_password_login
    from notifications.services import send_email

    normalized_email = email.strip().lower()
    validate_real_email_domain(normalized_email)
    if record_attempt("email-otp", normalized_email, window=OTP_RATE_LIMIT_WINDOW) > OTP_RATE_LIMIT_MAX:
        raise OTPRateLimitError("Maximum OTP requests exceeded. Please try again later.")

    brand = brand_name()
    user = UserModel.objects.filter(email__iexact=normalized_email).first()
    if user is not None and requires_password_login(user):
        send_email(
            email=normalized_email,
            subject=f"{brand} sign-in",
            message="Your account signs in with its password. Use 'Forgot password' if you need a new one.",
        )
        return None

    EmailOTPRequest.objects.filter(email=normalized_email, purpose=purpose, is_used=False).update(is_used=True)
    otp_code = _generate_email_otp_code()
    otp_request = EmailOTPRequest.objects.create(
        email=normalized_email,
        otp_hash=make_password(otp_code),
        purpose=purpose,
        expires_at=timezone.now() + timedelta(seconds=settings.ACCOUNTS_OTP_EXPIRY_SECONDS),
    )
    minutes = settings.ACCOUNTS_OTP_EXPIRY_SECONDS // 60
    send_email(
        email=normalized_email,
        subject=f"Your {brand} verification code",
        message=f"Your verification code is: {otp_code}. It is valid for {minutes} minutes.",
    )
    return otp_request


def verify_email_otp(*, email: str, otp_code: str, purpose: str) -> EmailOTPRequest:
    """
    Validate an email code and consume it.

    The row is locked while counting, so parallel guesses cannot exceed the attempt limit.
    """
    normalized_email = email.strip().lower()
    max_attempts = settings.ACCOUNTS_OTP_MAX_ATTEMPTS
    with transaction.atomic():
        otp_request = (
            EmailOTPRequest.objects.select_for_update()
            .filter(email=normalized_email, purpose=purpose)
            .order_by("-id")
            .first()
        )
        if otp_request is None:
            error = "No active code was found. Request a new one."
        elif otp_request.is_used:
            error = "This code has already been used."
        elif timezone.now() > otp_request.expires_at:
            error = "This code has expired."
        elif otp_request.attempt_count >= max_attempts:
            error = "Maximum verification attempts exceeded."
        elif not check_password(otp_code, otp_request.otp_hash):
            otp_request.attempt_count += 1
            otp_request.save(update_fields=["attempt_count", "updated_at"])
            error = (
                "Maximum verification attempts exceeded."
                if otp_request.attempt_count >= max_attempts
                else "The code is incorrect."
            )
        else:
            error = ""
            otp_request.is_used = True
            otp_request.save(update_fields=["is_used", "updated_at"])
    if error:  # raised outside the transaction so the attempt count is kept
        raise OTPVerificationError(error)
    return otp_request


@transaction.atomic
def login_or_create_customer_by_email(*, email: str, name: str = "") -> CustomerProfile:
    """The customer account for an email address whose ownership has just been proved."""
    normalized_email = email.strip().lower()
    currency = get_default_currency()
    if currency is None:
        raise ValueError("No default currency configured.")

    user = UserModel.objects.filter(email__iexact=normalized_email).order_by("id").first()
    if user is None:
        first_name, _, last_name = name.strip().partition(" ")
        user = UserModel(
            username=normalized_email, email=normalized_email, first_name=first_name, last_name=last_name
        )
        user.set_unusable_password()
        user.save()
    else:
        _refuse_privileged(user)
    profile, _ = CustomerProfile.objects.get_or_create(user=user, defaults={"preferred_currency": currency})
    return profile
