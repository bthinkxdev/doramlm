"""HTTP views for the accounts app; thin request parsing delegating to selectors/services."""

from __future__ import annotations

import json
from typing import Any

from core.params import to_int
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.forms import AddressForm, SubscriptionCreateForm
from accounts.selectors import (
    get_address_by_id,
    get_customer_dashboard_context,
    get_customer_subscription_by_id,
    get_customer_subscriptions,
    get_saved_addresses,
    get_saved_payment_methods,
    get_wishlist,
)
from accounts.services import create_address, delete_address, delete_saved_payment_method, update_address
from accounts.subscription_services import (
    cancel_subscription,
    create_subscription,
    pause_subscription,
    resume_subscription,
)


def _json_body(request: HttpRequest) -> dict[str, Any]:
    """The JSON object in the request body; empty for anything else."""
    content_type = request.headers.get("Content-Type", "")
    if not content_type.startswith("application/json"):
        return {}
    if not request.body:
        return {}
    try:
        data = json.loads(request.body)
    except ValueError:  # not JSON, or not UTF-8
        return {}
    return data if isinstance(data, dict) else {}


def _error_response(message: str, status: int = 400, code: str = "error") -> JsonResponse:
    return JsonResponse({"success": False, "code": code, "message": message}, status=status)


def _success_response(data: dict[str, Any] | None = None, status: int = 200) -> JsonResponse:
    payload: dict[str, Any] = {"success": True}
    if data:
        payload.update(data)
    return JsonResponse(payload, status=status)


def _serialize_address(address) -> dict[str, Any]:
    return {
        "id": address.pk,
        "label": address.label,
        "line1": address.line1,
        "line2": address.line2,
        "city": address.city,
        "state": getattr(address, "state", ""),
        "pincode": getattr(address, "pincode", ""),
        "is_default": address.is_default,
    }


def _serialize_payment_method(method) -> dict[str, Any]:
    return {
        "id": method.pk,
        "card_brand": method.card_brand,
        "last4": method.last4,
        "expiry_month": method.expiry_month,
        "expiry_year": method.expiry_year,
        "is_default": method.is_default,
    }


def _serialize_order(order) -> dict[str, Any]:
    return {
        "id": order.pk,
        "order_number": order.order_number,
        "order_status": order.order_status,
        "total_amount": str(order.total_amount),
        "created_at": order.created_at.isoformat(),
    }


def _wants_json(request: HttpRequest) -> bool:
    """Return True when the client expects a JSON API response."""
    # The type is checked first: once form data has been read, the raw body cannot be.
    content_type = request.headers.get("Content-Type", "")
    if content_type.startswith("application/json") and request.body:
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept and "text/html" not in accept


@login_required
@require_GET
def dashboard_view(request: HttpRequest) -> HttpResponse:
    """Customer account dashboard."""
    context = get_customer_dashboard_context(user=request.user)
    if context is None:
        if _wants_json(request):
            return _error_response("Customer profile not found.", status=404)
        return render(
            request,
            "accounts/dashboard.html",
            {"error_message": "Customer profile not found."},
            status=404,
        )
    if _wants_json(request):
        return _success_response(
            {
                "profile": {
                    "id": context.profile.pk,
                    "phone": context.profile.phone,
                    "phone_verified": context.profile.phone_verified,
                    "preferred_language": context.profile.preferred_language,
                    "preferred_currency": context.profile.preferred_currency.code,
                },
                "default_address": (
                    _serialize_address(context.default_address) if context.default_address else None
                ),
                "recent_orders": [_serialize_order(o) for o in context.recent_orders],
                "unread_notification_count": context.unread_notification_count,
            }
        )
    return render(request, "accounts/dashboard.html", {"dashboard": context})


from accounts.forms import CustomerProfileEditForm

@login_required
@require_http_methods(["GET", "POST"])
def edit_profile_view(request: HttpRequest) -> HttpResponse:
    """Edit retail customer profile and default address."""
    from accounts.selectors import get_customer_dashboard_context
    context = get_customer_dashboard_context(user=request.user)
    if not context:
        return redirect("accounts:dashboard")
        
    profile = context.profile
    address = context.default_address
    
    initial = {
        "name": request.user.get_full_name(),
        "email": request.user.email or request.user.username,
        "phone": profile.phone,
    }
    if address:
        initial.update({
            "address_line1": address.line1,
            "address_line2": address.line2,
            "city": address.city,
            "state": address.state,
            "pincode": address.pincode,
        })
        
    if request.method == "POST":
        form = CustomerProfileEditForm(request.POST, initial=initial)
        if form.is_valid():
            name = form.cleaned_data["name"]
            if name:
                parts = name.split(" ", 1)
                request.user.first_name = parts[0]
                request.user.last_name = parts[1] if len(parts) > 1 else ""
                request.user.save(update_fields=["first_name", "last_name"])
            
            if profile.phone != form.cleaned_data["phone"]:
                profile.phone = form.cleaned_data["phone"]
                profile.phone_verified = False
                profile.save(update_fields=["phone", "phone_verified", "updated_at"])
            
            line1 = form.cleaned_data["address_line1"]
            if line1:
                city = form.cleaned_data.get("city")
                line2 = form.cleaned_data.get("address_line2", "")
                state = form.cleaned_data.get("state", "")
                pincode = form.cleaned_data.get("pincode", "")
                
                if address:
                    address.line1 = line1
                    address.line2 = line2
                    if city:
                        address.city = city
                    address.state = state
                    address.pincode = pincode
                    address.save(update_fields=["line1", "line2", "city", "state", "pincode", "updated_at"])
                else:
                    from accounts.models import Address
                    from accounts.services import set_default_address
                    new_addr = Address.objects.create(
                        customer_profile=profile,
                        line1=line1,
                        line2=line2,
                        city=city if city else "",
                        state=state,
                        pincode=pincode,
                        label="Default Address"
                    )
                    set_default_address(customer_profile=profile, address_id=new_addr.pk)
                    
            from django.contrib import messages
            messages.success(request, "Profile updated successfully.")
            return redirect("accounts:dashboard")
    else:
        form = CustomerProfileEditForm(initial=initial)
        
    return render(request, "accounts/edit_profile.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
def address_list_create_view(request: HttpRequest) -> HttpResponse:
    """List saved addresses or create a new one."""
    profile = request.user.customer_profile
    if request.method == "GET":
        page = to_int(request.GET.get("page"), 1)
        data = get_saved_addresses(customer_profile=profile, page=page)
        return _success_response(
            {
                "addresses": [_serialize_address(a) for a in data["results"]],
                "pagination": {
                    "page": data["page"],
                    "total_count": data["total_count"],
                    "has_next": data["has_next"],
                },
            }
        )
    data = _json_body(request) or request.POST.dict()
    form = AddressForm(data)
    if not form.is_valid():
        return _error_response(str(form.errors), code="validation_error")
    address = create_address(
        customer_profile=profile,
        label=form.cleaned_data["label"],
        line1=form.cleaned_data["line1"],
        line2=form.cleaned_data.get("line2", ""),
        city=form.cleaned_data.get("city", ""),
        state=form.cleaned_data.get("state", ""),
        pincode=form.cleaned_data.get("pincode", ""),
        is_default=form.cleaned_data.get("is_default", False),
    )
    return _success_response({"address": _serialize_address(address)}, status=201)


@login_required
@require_http_methods(["PUT", "PATCH", "DELETE"])
def address_detail_view(request: HttpRequest, address_id: int) -> HttpResponse:
    """Update or delete a saved address."""
    profile = request.user.customer_profile
    if request.method == "DELETE":
        delete_address(customer_profile=profile, address_id=address_id)
        return _success_response()

    data = _json_body(request)
    form = AddressForm(data)
    if not form.is_valid():
        return _error_response(str(form.errors), code="validation_error")
    address = update_address(
        customer_profile=profile,
        address_id=address_id,
        label=form.cleaned_data["label"],
        line1=form.cleaned_data["line1"],
        line2=form.cleaned_data.get("line2", ""),
        city=form.cleaned_data.get("city", ""),
        state=form.cleaned_data.get("state", ""),
        pincode=form.cleaned_data.get("pincode", ""),
        is_default=form.cleaned_data.get("is_default", False),
    )
    address = get_address_by_id(address_id=address.pk, customer_profile=profile)
    return _success_response({"address": _serialize_address(address)})


@login_required
@require_GET
def payment_methods_list_view(request: HttpRequest) -> HttpResponse:
    """List saved payment methods (token metadata only)."""
    page = to_int(request.GET.get("page"), 1)
    data = get_saved_payment_methods(customer_profile=request.user.customer_profile, page=page)
    return _success_response(
        {
            "payment_methods": [_serialize_payment_method(m) for m in data["results"]],
            "pagination": {
                "page": data["page"],
                "total_count": data["total_count"],
                "has_next": data["has_next"],
            },
        }
    )


@login_required
@require_POST
def payment_method_delete_view(request: HttpRequest, payment_method_id: int) -> HttpResponse:
    """Delete a saved payment method."""
    delete_saved_payment_method(
        customer_profile=request.user.customer_profile,
        payment_method_id=payment_method_id,
    )
    return _success_response()



@require_GET
def wishlist_shared_view(request: HttpRequest) -> HttpResponse:
    """Read-only shared wishlist via signed token — no auth required."""
    token = request.GET.get("token", "")
    view = get_wishlist(share_token=token)
    if view is None:
        return JsonResponse({"error": "Invalid or expired wishlist link."}, status=404)
    return JsonResponse(
        {
            "readonly": True,
            "items": [
                {"product_id": item.product_id, "name": item.product.name} for item in view.items
            ],
        }
    )


@login_required
@require_POST
def wishlist_add_view(request: HttpRequest) -> HttpResponse:
    """Add a product to the authenticated customer's wishlist."""
    from accounts.subscription_services import add_to_wishlist, get_or_create_wishlist

    product_id = to_int(request.POST.get("product_id"))
    wishlist = get_or_create_wishlist(request=request)
    add_to_wishlist(wishlist=wishlist, product_id=product_id)
    return JsonResponse({"status": "added"})

@require_POST
def wishlist_remove_view(request: HttpRequest) -> HttpResponse:
    """Remove a product from the customer's wishlist (guest or authenticated)."""
    from accounts.subscription_services import get_or_create_wishlist, remove_from_wishlist

    product_id = to_int(request.POST.get("product_id"))
    wishlist = get_or_create_wishlist(request=request)
    remove_from_wishlist(wishlist=wishlist, product_id=product_id)
    return redirect("accounts:wishlist")

@require_POST
def wishlist_shared_mutate_view(request: HttpRequest) -> HttpResponse:
    """Mutations via share token are forbidden."""
    token = request.POST.get("token", "")
    if token:
        return JsonResponse({"error": "Shared wishlists are read-only."}, status=403)
    return JsonResponse({"error": "Authentication required."}, status=401)

@require_GET
def wishlist_view(request: HttpRequest) -> HttpResponse:
    """Render the customer's wishlist page (guest or authenticated)."""
    if request.user.is_authenticated and hasattr(request.user, "customer_profile"):
        profile = request.user.customer_profile
        view = get_wishlist(customer_profile=profile)
    else:
        session_key = request.session.session_key
        view = get_wishlist(session_key=session_key) if session_key else None
        if view and view.wishlist:
            request.session["guest_wishlist_id"] = view.wishlist.pk

    if view is None:
        response = render(request, "accounts/wishlist.html", {"items": []})
    else:
        response = render(request, "accounts/wishlist.html", {"wishlist": view.wishlist, "items": view.items})
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response["Pragma"] = "no-cache"
    return response


@login_required
@require_GET
def subscription_list_view(request: HttpRequest) -> HttpResponse:
    """List the authenticated customer's subscriptions."""
    profile = request.user.customer_profile
    subscriptions = get_customer_subscriptions(customer_profile=profile)
    return render(request, "accounts/subscription_list.html", {"subscriptions": subscriptions})


@login_required
@require_http_methods(["GET", "POST"])
def subscription_create_view(request: HttpRequest) -> HttpResponse:
    if request.method == "GET":
        initial = {}
        product_id = request.GET.get("product_id")
        if product_id:
            initial["product_id"] = product_id
        return render(request, "accounts/subscription_create.html", {"form": SubscriptionCreateForm(initial=initial)})

    data = _json_body(request) or request.POST.dict()
    form = SubscriptionCreateForm(data)
    if not form.is_valid():
        if _wants_json(request):
            return _error_response(str(form.errors), code="validation_error")
        return render(
            request,
            "accounts/subscription_create.html",
            {"form": form, "errors": form.errors},
            status=400,
        )
    subscription = create_subscription(
        customer_profile=request.user.customer_profile,
        product_id=form.cleaned_data["product_id"],
        delivery_address_id=form.cleaned_data["delivery_address_id"],
        frequency=form.cleaned_data["frequency"],
        next_run_date=form.cleaned_data["next_run_date"],
        quantity=form.cleaned_data["quantity"],
        created_by=request.user,
    )
    if _wants_json(request):
        return _success_response({"subscription_id": subscription.pk}, status=201)
    return redirect("accounts:subscription-list")


@login_required
@require_POST
def subscription_pause_view(request: HttpRequest, subscription_id: int) -> HttpResponse:
    """Pause a subscription owned by the current customer."""
    subscription = get_customer_subscription_by_id(
        subscription_id=subscription_id, customer_profile=request.user.customer_profile
    )
    if subscription is None:
        return _error_response("Subscription not found.", status=404)
    pause_subscription(subscription=subscription)
    return _success_response()


@login_required
@require_POST
def subscription_resume_view(request: HttpRequest, subscription_id: int) -> HttpResponse:
    """Resume a paused subscription owned by the current customer."""
    subscription = get_customer_subscription_by_id(
        subscription_id=subscription_id, customer_profile=request.user.customer_profile
    )
    if subscription is None:
        return _error_response("Subscription not found.", status=404)
    resume_subscription(subscription=subscription)
    return _success_response()


@login_required
@require_POST
def subscription_cancel_view(request: HttpRequest, subscription_id: int) -> HttpResponse:
    """Cancel a subscription owned by the current customer."""
    subscription = get_customer_subscription_by_id(
        subscription_id=subscription_id, customer_profile=request.user.customer_profile
    )
    if subscription is None:
        return _error_response("Subscription not found.", status=404)
    cancel_subscription(subscription=subscription)
    return _success_response()


@require_http_methods(["GET"])
def customer_invoice_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """The HTML invoice, visible only to the buyer or order staff."""
    from core.services import get_site_settings
    from orders.access import get_viewable_order

    order = get_viewable_order(request, pk)
    return render(request, "shared/order_invoice.html", {"order": order, "site_settings": get_site_settings()})
