"""Sign-in, registration, one-time codes and session management."""

from __future__ import annotations

import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts import security
from accounts.exceptions import GoogleAuthError, OTPRateLimitError, OTPVerificationError
from accounts.forms import (
    EmailOTPRequestForm,
    EmailOTPVerifyForm,
    EmailRegistrationForm,
    GoogleLoginForm,
    OTPRequestForm,
    OTPVerifyForm,
)
from accounts.models import OTPPurpose
from accounts.services import (
    authenticate_google,
    login_or_create_customer_by_email,
    login_or_create_customer_by_phone,
    register_customer_email,
    request_email_otp,
    request_otp,
    verify_email_otp,
    verify_otp,
)
from core import image_captcha, meta_pixel
from core.decorators import rate_limit
from core.exceptions import BusinessError
from core.middleware import get_client_ip
from core.params import to_int
from core.redirects import home_url, safe_next

User = get_user_model()
BACKEND = "django.contrib.auth.backends.ModelBackend"
OTP_EMAIL_SESSION_KEY = "otp_email"


def finish_login(request: HttpRequest, user, next_url: str = "") -> HttpResponse:
    """Start the session and send the person to the right place."""
    login(request, user, backend=BACKEND)
    if security.is_staff_user(user):
        request.session.set_expiry(settings.STAFF_SESSION_AGE)
    return redirect(safe_next(request, next_url, home_url(user)))


def password_login(request: HttpRequest, identifier: str, password: str):
    """
    Authenticate by username or email with per-account and per-address throttling.

    Returns (user or None, error message).
    """
    identifier = identifier.strip()
    address = get_client_ip(request) or "unknown"
    limit, window = settings.LOGIN_FAILURE_LIMIT, settings.LOGIN_FAILURE_WINDOW
    if security.is_throttled("login", identifier, limit=limit) or security.is_throttled(
        "login-ip", address, limit=limit * 5
    ):
        return None, "Too many failed attempts. Wait 15 minutes and try again."
    username = identifier
    if "@" in identifier and not User.objects.filter(username=identifier).exists():
        matches = list(User.objects.filter(email__iexact=identifier).values_list("username", flat=True)[:2])
        username = matches[0] if len(matches) == 1 else identifier
    user = authenticate(request, username=username, password=password)
    if user is None:
        security.record_attempt("login", identifier, window=window)
        security.record_attempt("login-ip", address, window=window)
        return None, "The sign-in details are not correct."
    security.clear_attempts("login", identifier)
    return user, ""


@sensitive_post_parameters("password")
@never_cache
@require_http_methods(["GET", "POST"])
def login_view(request: HttpRequest) -> HttpResponse:
    next_url = request.POST.get("next") or request.GET.get("next", "")
    if request.user.is_authenticated:
        return redirect(safe_next(request, next_url, home_url(request.user)))
    error, identifier = "", ""
    if request.method == "POST":
        identifier = request.POST.get("identifier", "")
        user, error = password_login(request, identifier, request.POST.get("password", ""))
        if user is not None:
            meta_pixel.queue_event(request, "Login", {"login_method": "password"}, custom=True)
            return finish_login(request, user, next_url)
    return render(
        request,
        "accounts/login.html",
        {"error_message": error, "identifier": identifier, "next": next_url},
        status=401 if error else 200,
    )


@sensitive_post_parameters("password")
@never_cache
@require_http_methods(["GET", "POST"])
def email_register_view(request: HttpRequest) -> HttpResponse:
    """Create a retail customer account. This never creates a network membership."""
    if request.user.is_authenticated:
        return redirect(home_url(request.user))
    form = EmailRegistrationForm(request.POST or None)
    if request.method == "POST":
        address = get_client_ip(request) or "unknown"
        if security.record_attempt("register", address, window=3600) > 20:
            form.add_error(None, "Too many registrations from this connection. Try again later.")
        elif form.is_valid():
            try:
                profile = register_customer_email(
                    email=form.cleaned_data["email"],
                    password=form.cleaned_data["password"],
                    name=form.cleaned_data["name"],
                )
            except ValueError as exc:
                form.add_error("email", str(exc))
            else:
                meta_pixel.queue_event(
                    request, "CompleteRegistration", {"status": True, "registration_method": "email"}
                )
                return finish_login(request, profile.user)
        return render(request, "accounts/register.html", {"form": form, "errors": form.errors}, status=400)
    return render(request, "accounts/register.html", {"form": form})


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    logout(request)
    return redirect("home")


# --- emailed one-time codes (retail customers) -------------------------------------------------
def _otp_page(request, form, next_url, status=200):
    return render(
        request,
        "accounts/email_otp_request.html",
        {"form": form, "next": next_url, "captcha_bust": int(time.time() * 1000)},
        status=status,
    )


@never_cache
@require_http_methods(["GET", "POST"])
@rate_limit("email-otp-address", limit=30, window=3600)
def email_otp_request_view(request: HttpRequest) -> HttpResponse:
    next_url = request.POST.get("next") or request.GET.get("next", "")
    if request.user.is_authenticated:
        return redirect(safe_next(request, next_url, home_url(request.user)))
    if request.method == "GET":
        return _otp_page(request, EmailOTPRequestForm(), next_url)
    form = EmailOTPRequestForm(request.POST)
    if not form.is_valid():
        return _otp_page(request, form, next_url, 400)
    try:
        image_captcha.verify_answer(
            request,
            image_captcha.extract_image_captcha_value(request),
            scope="customer_login",
            ip_address=get_client_ip(request) or "",
        )
        request_email_otp(email=form.cleaned_data["email"], purpose=OTPPurpose.LOGIN)
    except ValidationError as exc:
        form.add_error(None, " ".join(exc.messages))
        return _otp_page(request, form, next_url, 400)
    except OTPRateLimitError as exc:
        form.add_error(None, str(exc))
        return _otp_page(request, form, next_url, 429)
    # This browser passed the check for this address, so it may ask for the code again.
    request.session[OTP_EMAIL_SESSION_KEY] = form.cleaned_data["email"]
    query = urlencode({"email": form.cleaned_data["email"], "next": next_url})
    return redirect(f"{reverse('accounts:verify-email-otp')}?{query}")


@never_cache
@require_http_methods(["GET", "POST"])
def email_otp_verify_view(request: HttpRequest) -> HttpResponse:
    email = (request.POST.get("email") or request.GET.get("email", "")).strip().lower()
    next_url = request.POST.get("next") or request.GET.get("next", "")
    if request.user.is_authenticated:
        return redirect(safe_next(request, next_url, home_url(request.user)))
    context = {"email": email, "purpose": OTPPurpose.LOGIN, "next": next_url}
    if request.method == "GET":
        context["form"] = EmailOTPVerifyForm(initial={"email": email})
        return render(request, "accounts/email_otp_verify.html", context)
    form = EmailOTPVerifyForm(request.POST)
    context["form"] = form
    if form.is_valid():
        try:
            # The purpose is fixed here: a code requested for one thing cannot be used for another.
            verify_email_otp(email=email, otp_code=form.cleaned_data["otp_code"], purpose=OTPPurpose.LOGIN)
            profile = login_or_create_customer_by_email(email=email)
        except (OTPVerificationError, BusinessError) as exc:
            form.add_error("otp_code", str(exc))
        else:
            from orders.services import claim_guest_orders

            claim_guest_orders(profile)
            return finish_login(request, profile.user, next_url)
    return render(request, "accounts/email_otp_verify.html", context, status=400)


@require_POST
@rate_limit("email-otp-address", limit=30, window=3600)
def resend_email_otp_view(request: HttpRequest) -> HttpResponse:
    """
    Send the code again, only to the address this browser already passed the check for.

    Otherwise this would be a way to make the shop email anyone without the security check.
    """
    email = request.POST.get("email", "").strip().lower()
    next_url = request.POST.get("next", "")
    wants_json = request.headers.get("Accept", "").startswith("application/json")
    sent, message, status = False, "", 400
    if not email or request.session.get(OTP_EMAIL_SESSION_KEY) != email:
        message, status = "Please enter your email address and the security check again.", 403
    else:
        try:
            request_email_otp(email=email, purpose=OTPPurpose.LOGIN)
        except OTPRateLimitError as exc:
            message, status = str(exc), 429
        except ValidationError as exc:
            message = " ".join(exc.messages)
        else:
            sent, message, status = True, "A new verification code has been sent to your email.", 200
    if wants_json:
        return JsonResponse({"success": sent, "message": message}, status=status)
    (messages.success if sent else messages.error)(request, message)
    if status == 403:
        return redirect("accounts:login-email-otp")
    return redirect(f"{reverse('accounts:verify-email-otp')}?{urlencode({'email': email, 'next': next_url})}")


# --- phone codes and Google (JSON) --------------------------------------------------------------
def _json_error(message: str, status: int = 400, code: str = "error") -> JsonResponse:
    return JsonResponse({"success": False, "code": code, "message": message}, status=status)


def _require_phone_otp() -> None:
    if not settings.PHONE_OTP_ENABLED:
        raise Http404("SMS sign-in is not available.")


@require_POST
@rate_limit("phone-otp-address", limit=30, window=3600)
def otp_request_view(request: HttpRequest) -> HttpResponse:
    _require_phone_otp()
    form = OTPRequestForm(request.POST)
    if not form.is_valid():
        return _json_error("Check the phone number.", code="validation_error")
    try:
        otp = request_otp(phone=form.cleaned_data["phone"], purpose=form.cleaned_data["purpose"])
    except OTPRateLimitError as exc:
        return _json_error(str(exc), 429, "rate_limited")
    return JsonResponse({"success": True, "expires_at": otp.expires_at.isoformat()})


@require_POST
def otp_verify_view(request: HttpRequest) -> HttpResponse:
    _require_phone_otp()
    form = OTPVerifyForm(request.POST)
    if not form.is_valid():
        return _json_error("Check the code.", code="validation_error")
    phone, purpose = form.cleaned_data["phone"], form.cleaned_data["purpose"]
    try:
        verify_otp(phone=phone, otp_code=form.cleaned_data["otp_code"], purpose=purpose)
        if purpose not in (OTPPurpose.LOGIN, OTPPurpose.SIGNUP):
            return JsonResponse({"success": True, "verified": True})
        profile = login_or_create_customer_by_phone(phone=phone)
    except (OTPVerificationError, BusinessError) as exc:
        return _json_error(str(exc), code="verification_failed")
    login(request, profile.user, backend=BACKEND)
    return JsonResponse({"success": True, "user_id": profile.user_id})


@require_POST
def google_login_view(request: HttpRequest) -> HttpResponse:
    if not settings.GOOGLE_CLIENT_ID:
        raise Http404("Google sign-in is not available.")
    form = GoogleLoginForm(request.POST)
    if not form.is_valid():
        return _json_error("Missing token.", code="validation_error")
    try:
        profile = authenticate_google(google_id_token=form.cleaned_data["id_token"])
    except (GoogleAuthError, BusinessError) as exc:
        return _json_error(str(exc), 401, "google_auth_failed")
    login(request, profile.user, backend=BACKEND)
    return JsonResponse({"success": True, "user_id": profile.user_id})


# --- sessions -----------------------------------------------------------------------------------
@login_required
@require_GET
def sessions_view(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "accounts/sessions.html",
        {
            "sessions": security.active_sessions(request.user),
            "current_key": request.session.session_key,
            "events": request.user.login_events.all()[:20],
        },
    )


@login_required
@require_POST
def session_revoke_view(request: HttpRequest) -> HttpResponse:
    session_id = request.POST.get("session_id")
    count = security.revoke_sessions(
        request.user,
        # No id means "all other sessions"; an id that is not a number matches none.
        session_id=to_int(session_id, -1) if session_id else None,
        keep_key=request.session.session_key,
    )
    messages.success(request, f"Signed out {count} other session(s).")
    return redirect("accounts:sessions")


@require_GET
def verify_email_view(request: HttpRequest, token: str) -> HttpResponse:
    from members.services import verify_email

    try:
        verify_email(token)
    except BusinessError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, "Your email address is verified.")
    return redirect("portal:home" if request.user.is_authenticated else "accounts:login")
