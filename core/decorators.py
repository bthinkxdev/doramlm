"""Reusable view decorators for RBAC and rate limiting."""

from __future__ import annotations

import functools
from typing import Callable

from django.contrib.auth.views import redirect_to_login
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render

from core.middleware import get_client_ip

TOO_MANY_REQUESTS = "Too many requests. Please wait a few minutes and try again."


def role_required(*group_names: str, login_url: str | None = None):
    """
    Require authenticated user membership in at least one named Django group.

    Returns 403 JSON for API-style views and redirect for browser views.
    """

    def decorator(view_func: Callable) -> Callable:
        @functools.wraps(view_func)
        def wrapper(request: HttpRequest, *args, **kwargs) -> HttpResponse:
            if not request.user.is_authenticated:
                if request.headers.get("Accept", "").startswith("application/json"):
                    return JsonResponse(
                        {"success": False, "code": "auth_required", "message": "Login required."},
                        status=401,
                    )
                return redirect_to_login(request.get_full_path(), login_url=login_url)

            if request.user.is_superuser:
                return view_func(request, *args, **kwargs)

            if not request.user.groups.filter(name__in=group_names).exists():
                if request.headers.get("Accept", "").startswith("application/json"):
                    return JsonResponse(
                        {
                            "success": False,
                            "code": "forbidden",
                            "message": "Insufficient permissions.",
                        },
                        status=403,
                    )
                return redirect("accounts:dashboard")

            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator


def _too_many_requests(request: HttpRequest, window: int) -> HttpResponse:
    """A refusal in the shape the caller can show: page fragment, JSON or full page."""
    if request.headers.get("HX-Request"):
        # Partial updates only swap successful responses, so the message is sent as one.
        response = render(request, "checkout/partials/errors.html", {"errors": {"__all__": [TOO_MANY_REQUESTS]}})
    elif (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.headers.get("Accept", "").startswith("application/json")
    ):
        response = JsonResponse(
            {"success": False, "status": "error", "code": "rate_limited", "message": TOO_MANY_REQUESTS},
            status=429,
        )
    else:
        response = render(request, "429.html", {"message": TOO_MANY_REQUESTS}, status=429)
    response["Retry-After"] = str(window)
    return response


def rate_limit(
    scope: str,
    *,
    limit: int,
    window: int,
    identifier: Callable[[HttpRequest], str] | None = None,
    on_refuse: Callable[[HttpRequest], HttpResponse] | None = None,
):
    """
    Refuse a caller who sends more than ``limit`` POSTs of one kind within ``window`` seconds.

    Callers are told apart by network address unless ``identifier`` says otherwise; an empty
    identifier is not limited. The counter uses the strict cache, so a cache outage cannot
    silently switch the limit off. A page that swaps part of itself passes ``on_refuse`` to
    show the message where the visitor is looking.
    """

    def decorator(view_func: Callable) -> Callable:
        @functools.wraps(view_func)
        def wrapper(request: HttpRequest, *args, **kwargs) -> HttpResponse:
            if request.method == "POST":
                from accounts.security import record_attempt

                who = identifier(request) if identifier else get_client_ip(request) or "unknown"
                if who and record_attempt(scope, who, window=window) > limit:
                    return on_refuse(request) if on_refuse else _too_many_requests(request, window)
            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator
