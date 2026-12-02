"""URL routing for the accounts app."""

from __future__ import annotations

from django.contrib.auth import views as django_auth
from django.urls import path, reverse_lazy

from accounts import auth_views, views
from core.decorators import rate_limit

app_name = "accounts"


def _page(template: str) -> str:
    return f"accounts/{template}.html"


def _asked_email(request) -> str:
    return request.POST.get("email", "").strip().lower()


# Limited per connection and per mailbox, so nobody's inbox can be flooded with reset links.
_password_reset_request = rate_limit("password-reset-address", limit=30, window=3600)(
    rate_limit("password-reset-email", limit=5, window=3600, identifier=_asked_email)(
        django_auth.PasswordResetView.as_view(
            template_name=_page("password_reset"),
            email_template_name="accounts/password_reset_email.txt",
            subject_template_name="accounts/password_reset_subject.txt",
            success_url=reverse_lazy("accounts:password-reset-done"),
        )
    )
)


urlpatterns = [
    path("login/", auth_views.login_view, name="login"),
    path("register/", auth_views.email_register_view, name="register"),
    path("login/email-otp/", auth_views.email_otp_request_view, name="login-email-otp"),
    path("verify-email-otp/", auth_views.email_otp_verify_view, name="verify-email-otp"),
    path("resend-email-otp/", auth_views.resend_email_otp_view, name="resend-email-otp"),
    path("logout/", auth_views.logout_view, name="logout"),
    path("login/otp/request/", auth_views.otp_request_view, name="otp-request"),
    path("login/otp/verify/", auth_views.otp_verify_view, name="otp-verify"),
    path("login/google/", auth_views.google_login_view, name="login-google"),
    path("security/", auth_views.sessions_view, name="sessions"),
    path("security/revoke/", auth_views.session_revoke_view, name="session-revoke"),
    path("verify-email/<str:token>/", auth_views.verify_email_view, name="verify-email"),
    path("password/forgot/", _password_reset_request, name="forgot-password"),
    path(
        "password/forgot/sent/",
        django_auth.PasswordResetDoneView.as_view(template_name=_page("password_reset_done")),
        name="password-reset-done",
    ),
    path(
        "password/reset/<uidb64>/<token>/",
        django_auth.PasswordResetConfirmView.as_view(
            template_name=_page("password_reset_confirm"),
            success_url=reverse_lazy("accounts:password-reset-complete"),
        ),
        name="password-reset-confirm",
    ),
    path(
        "password/reset/complete/",
        django_auth.PasswordResetCompleteView.as_view(template_name=_page("password_reset_complete")),
        name="password-reset-complete",
    ),
    path(
        "password/change/",
        django_auth.PasswordChangeView.as_view(
            template_name=_page("password_change"), success_url=reverse_lazy("accounts:sessions")
        ),
        name="password-change",
    ),
    path("dashboard/", views.dashboard_view, name="dashboard"),
    path("profile/edit/", views.edit_profile_view, name="edit-profile"),
    path("dashboard/orders/<int:pk>/invoice/", views.customer_invoice_detail, name="customer-invoice"),
    path("addresses/", views.address_list_create_view, name="address-list-create"),
    path("addresses/<int:address_id>/", views.address_detail_view, name="address-detail"),
    path("payment-methods/", views.payment_methods_list_view, name="payment-methods-list"),
    path(
        "payment-methods/<int:payment_method_id>/delete/",
        views.payment_method_delete_view,
        name="payment-method-delete",
    ),

    path("wishlist/shared/", views.wishlist_shared_view, name="wishlist-shared"),
    path("wishlist/add/", views.wishlist_add_view, name="wishlist-add"),
    path("wishlist/remove/", views.wishlist_remove_view, name="wishlist-remove"),
    path(
        "wishlist/shared/mutate/",
        views.wishlist_shared_mutate_view,
        name="wishlist-shared-mutate",
    ),
    path("wishlist/", views.wishlist_view, name="wishlist"),

    path("subscriptions/", views.subscription_list_view, name="subscription-list"),
    path("subscriptions/create/", views.subscription_create_view, name="subscription-create"),
    path(
        "subscriptions/<int:subscription_id>/pause/",
        views.subscription_pause_view,
        name="subscription-pause",
    ),
    path(
        "subscriptions/<int:subscription_id>/resume/",
        views.subscription_resume_view,
        name="subscription-resume",
    ),
    path(
        "subscriptions/<int:subscription_id>/cancel/",
        views.subscription_cancel_view,
        name="subscription-cancel",
    ),
]
