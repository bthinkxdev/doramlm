"""Order management: filterable list, detail, and guarded status transitions."""

from __future__ import annotations

import re

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import F
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from audit import services as audit
from core.params import to_int
from dashboard.access import dashboard_required
from orders.exceptions import InvalidOrderStatusTransitionError, OrderNotEditableError
from orders.forms import OrderAddressForm
from orders.models import Order, OrderStatus
from orders.services import (
    ADDRESS_EDITABLE_STATUSES,
    ALLOWED_STATUS_TRANSITIONS,
    transition_order_status,
    update_order_delivery_address,
)

_STATUS_LABELS = dict(OrderStatus.choices)
# The barcode column holds 20 characters.
_ARTICLE_NUMBER = re.compile(r"[A-Z0-9]{6,20}")


@dashboard_required
@require_http_methods(["GET"])
def order_list(request: HttpRequest) -> HttpResponse:
    """Paginated, status-filterable, searchable order list.

    Split into two tabs: "Orders" (everything past checkout) and "Abandoned
    Checkouts" (CHECKOUT_PENDING — reached payment but never completed it).
    Both are real Order rows by design (see orders.services.place_order), so
    without this split abandoned checkouts would otherwise clutter the main
    list by default.
    """
    view = request.GET.get("view", "orders").strip()
    if view not in ("orders", "abandoned"):
        view = "orders"

    qs = Order.objects.select_related("customer_profile__user", "currency")

    if view == "abandoned":
        #These never reach success_at (still CHECKOUT_PENDING), so sort by last
        #activity instead — most recently touched/retried abandoned cart first.
        qs = qs.filter(order_status=OrderStatus.CHECKOUT_PENDING).order_by("-updated_at")
    else:
        #Sorted by success_at (when the order first became a real sale — online
        #payment confirmed or COD placed), not created_at: a retried/late payment
        #success reuses the SAME order row and only ever sets success_at, never
        #created_at, so sorting by created_at would permanently bury an order under
        #its original placement date even after it's just succeeded today. Unlike
        #updated_at, success_at is set once and doesn't move the row again on an
        #unrelated later change (a courier scan, an address edit). See
        #orders.models.Order.Meta.ordering for the same reasoning applied as the
        #model-level default.
        from django.db.models.functions import Coalesce
        qs = qs.exclude(order_status=OrderStatus.CHECKOUT_PENDING).order_by(
            Coalesce("success_at", "created_at").desc(), "-created_at"
        )

    status = request.GET.get("status", "").strip()
    if status and view == "orders":
        qs = qs.filter(order_status=status)
    from django.db.models import Q
    query = request.GET.get("q", "").strip()
    if query:
        qs = qs.filter(
            Q(order_number__icontains=query) |
            Q(customer_profile__user__first_name__icontains=query) |
            Q(customer_profile__user__last_name__icontains=query) |
            Q(customer_profile__phone__icontains=query)
        )

    from payments.models import PaymentStatus
    payment_status = request.GET.get("payment_status", "").strip()
    if payment_status:
        qs = qs.filter(payment_transactions__status=payment_status).distinct()

    paginator = Paginator(qs, 25)
    page_obj = paginator.get_page(request.GET.get("page"))

    params = request.GET.copy()
    params.pop("page", None)

    def _clear_url(param: str) -> str:
        p = request.GET.copy()
        p.pop("page", None)
        p.pop(param, None)
        return f"{request.path}?{p.urlencode()}" if p else request.path

    active_filters = []
    if status and view == "orders":
        active_filters.append({"label": _STATUS_LABELS.get(status, status), "clear_url": _clear_url("status")})
    if payment_status:
        active_filters.append({
            "label": f"Payment: {dict(PaymentStatus.choices).get(payment_status, payment_status)}",
            "clear_url": _clear_url("payment_status"),
        })
    if query:
        active_filters.append({"label": f'Search: "{query}"', "clear_url": _clear_url("q")})

    abandoned_count = Order.objects.filter(order_status=OrderStatus.CHECKOUT_PENDING).count()
    orderable_statuses = [
        (value, label) for value, label in OrderStatus.choices if value != OrderStatus.CHECKOUT_PENDING
    ]

    context = {
        "nav_section": "orders",
        "page_title": "Orders",
        "page_obj": page_obj,
        "objects": page_obj.object_list,
        "statuses": orderable_statuses,
        "payment_statuses": PaymentStatus.choices,
        "current_status": status,
        "current_payment_status": payment_status,
        "search_query": query,
        "querystring": params.urlencode(),
        "active_filters": active_filters,
        "current_view": view,
        "abandoned_count": abandoned_count,
    }
    return render(request, "dashboard/orders/list.html", context)


@dashboard_required(log_read="orders.order")
@require_http_methods(["GET"])
def order_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """Order detail with line items, status history, POD and payments."""
    order = get_object_or_404(
        Order.objects.select_related("customer_profile__user", "currency"), pk=pk
    )
    items = order.items.select_related("product", "variant").all()
    history = order.status_history.select_related("changed_by").all()
    payments = order.payment_transactions.select_related("currency").all()
    pod = getattr(order, "proof_of_delivery", None)

    #only the actually-valid next statuses — CONFIRMED is the sole trigger for AWB
    #creation, so an admin must never be able to pick an arbitrary status here.
    next_statuses = ALLOWED_STATUS_TRANSITIONS.get(order.order_status, set())
    allowed_choices = [(value, _STATUS_LABELS[value]) for value in next_statuses]

    snapshot = order.delivery_address_snapshot or {}
    address_form = OrderAddressForm(initial={
        "name": snapshot.get("name", ""),
        "email": snapshot.get("email", ""),
        "phone": snapshot.get("phone", ""),
        "line1": snapshot.get("line1", ""),
        "line2": snapshot.get("line2", ""),
        "city": snapshot.get("city", ""),
        "state": snapshot.get("state", ""),
        "pincode": snapshot.get("pincode", ""),
    })

    context = {
        "nav_section": "orders",
        "page_title": f"Order {order.order_number}",
        "order": order,
        "items": items,
        "history": history,
        "payments": payments,
        "pod": pod,
        "allowed_choices": allowed_choices,
        "address_form": address_form,
        "address_editable": order.order_status in ADDRESS_EDITABLE_STATUSES,
    }
    return render(request, "dashboard/orders/detail.html", context)


@dashboard_required
@require_POST
def order_transition(request: HttpRequest, pk: int) -> HttpResponse:
    """Apply a status transition through the orders service state machine."""
    order = get_object_or_404(Order, pk=pk)
    new_status = request.POST.get("new_status", "")
    note = request.POST.get("note", "")
    try:
        transition_order_status(
            order=order, new_status=new_status, actor=request.user, note=note, force=False
        )
        messages.success(
            request, f"Order moved to {dict(OrderStatus.choices).get(new_status, new_status)}."
        )
    except InvalidOrderStatusTransitionError as exc:
        messages.error(request, str(exc))
    return redirect("dashboard:order-detail", pk=pk)


@dashboard_required
@require_http_methods(["GET"])
def order_invoice_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """Render the HTML invoice for an order."""
    from core.models import SiteSettings
    order = get_object_or_404(
        Order.objects.select_related("customer_profile__user", "currency"), pk=pk
    )
    
    context = {
        "order": order,
        "site_settings": SiteSettings.objects.first(),
    }
    return render(request, "shared/order_invoice.html", context)


@dashboard_required
@require_http_methods(["POST"])
def order_bulk_invoice_detail(request: HttpRequest) -> HttpResponse:
    """Render the HTML bulk invoice for selected orders."""
    from core.models import SiteSettings
    
    order_ids = [number for number in (to_int(v) for v in request.POST.getlist("order_ids")) if number]
    if not order_ids:
        messages.error(request, "No orders selected for printing.")
        return redirect("dashboard:order-list")
        
    orders_qs = Order.objects.select_related(
        "customer_profile__user", "currency"
    ).filter(pk__in=order_ids).order_by(F("success_at").desc(nulls_last=True), "-created_at")
    
    context = {
        "orders": orders_qs,
        "site_settings": SiteSettings.objects.first(),
    }
    return render(request, "shared/order_bulk_invoice.html", context)

@dashboard_required
@require_POST
def order_address_update(request: HttpRequest, pk: int) -> HttpResponse:
    """Manually update an order's frozen delivery address snapshot."""
    order = get_object_or_404(Order, pk=pk)
    reason = request.POST.get("reason", "").strip()[:300]
    if not reason:
        messages.error(request, "Give a reason for changing the address. It is saved in the audit trail.")
        return redirect("dashboard:order-detail", pk=pk)
    form = OrderAddressForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Could not update address: please check the fields and try again.")
        return redirect("dashboard:order-detail", pk=pk)

    try:
        update_order_delivery_address(order=order, data=form.cleaned_data, actor=request.user, reason=reason)
        messages.success(request, "Delivery address updated.")
    except OrderNotEditableError as exc:
        messages.error(request, str(exc))

    return redirect("dashboard:order-detail", pk=pk)


@dashboard_required
@require_POST
def order_tracking_update(request: HttpRequest, pk: int) -> HttpResponse:
    """Enter, replace or clear an order's India Post barcode by hand."""
    from django.db import IntegrityError

    from indiapost.models import IndiaPostShipment, ShipmentStatus

    order = get_object_or_404(Order, pk=pk)
    tracking_id = "".join(request.POST.get("waybill_number", "").split()).upper()
    if tracking_id and not _ARTICLE_NUMBER.fullmatch(tracking_id):
        messages.error(request, "Enter the India Post article number: letters and digits only, for example EE123456789IN.")
        return redirect("dashboard:order-detail", pk=pk)
    audit.record(
        action="order.tracking_submitted",
        entity=order,
        after={"carrier": "indiapost", "tracking_id": tracking_id},
        request=request,
    )

    if tracking_id:
        try:
            shipment, _created = IndiaPostShipment.objects.get_or_create(order=order)
            shipment.barcode_number = tracking_id
            #Manual = entered by hand: tracked like any booked article, never auto-submitted
            shipment.tracking_status = ShipmentStatus.MANUAL
            shipment.error_message = ""
            shipment.save(update_fields=["barcode_number", "tracking_status", "error_message", "updated_at"])
        except IntegrityError:
            messages.error(request, f"Tracking ID {tracking_id} is already assigned to another order.")
            return redirect("dashboard:order-detail", pk=pk)

        if order.delivery_partner != "indiapost":
            order.delivery_partner = "indiapost"
            order.save(update_fields=["delivery_partner", "updated_at"])
        messages.success(request, f"India Post Tracking ID saved: {tracking_id}")
    elif order.active_shipment:
        shipment = order.active_shipment
        shipment.barcode_number = None
        shipment.tracking_status = ShipmentStatus.INITIATED
        shipment.save(update_fields=["barcode_number", "tracking_status", "updated_at"])
        messages.info(request, "India Post Tracking ID cleared.")
    return redirect("dashboard:order-detail", pk=pk)
