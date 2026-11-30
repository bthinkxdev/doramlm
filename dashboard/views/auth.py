"""Authentication views for the admin dashboard (staff login/logout)."""

from __future__ import annotations

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache

from accounts.auth_views import password_login
from core.redirects import safe_next
from dashboard.access import user_can_access_dashboard


@never_cache
def login_view(request: HttpRequest) -> HttpResponse:
    """Render and process the dashboard staff login form."""
    if user_can_access_dashboard(request.user):
        return redirect("dashboard:home")

    next_url = request.GET.get("next") or request.POST.get("next") or reverse("dashboard:home")

    if request.method == "POST":
        user, error = password_login(
            request, request.POST.get("email", ""), request.POST.get("password", "")
        )
        if user is None:
            messages.error(request, error)
        elif not user_can_access_dashboard(user):
            messages.error(request, "This account does not have dashboard access.")
        else:
            auth_login(request, user)
            request.session.set_expiry(settings.STAFF_SESSION_AGE)
            return redirect(safe_next(request, next_url, reverse("dashboard:home")))

    return render(request, "dashboard/login.html", {"next": next_url})


@never_cache
def logout_view(request: HttpRequest) -> HttpResponse:
    """Log the user out and return to the dashboard login page."""
    auth_logout(request)
    return redirect("dashboard:login")
