"""HTTP views for the checkout app."""

from __future__ import annotations

import logging
import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from accounts.selectors import get_address_by_id, get_saved_addresses
from cart.selectors import get_cart_for_request, get_cart_summary
from cart.services import get_or_create_cart
from checkout.forms import CheckoutAddressForm, CheckoutDeliveryForm, CheckoutPaymentForm
from checkout.exceptions import CheckoutSessionError
from checkout.services import create_checkout_session, place_order, token_quote, update_checkout_session
from accounts.models import Address
from catalog.exceptions import InsufficientStockError
from core.decorators import TOO_MANY_REQUESTS, rate_limit
from core.exceptions import BusinessError
from core.money import to_paise
from marketing.exceptions import InvalidCouponError
from members.models import Member
from orders.access import access_token, get_viewable_order, remember_order
from orders.models import OrderStatus, PaymentState
from core.validators import MOBILE_ERROR, PINCODE_ERROR, normalize_indian_mobile, normalize_pincode
from core import meta_pixel

from payments import razorpay
from payments.models import PaymentTransaction
from payments.registry import available_gateways
from payments.services import process_payment, verify_checkout_return

logger = logging.getLogger(__name__)

_FIELD_LIMITS = {
    "guest_name": 150,
    "guest_email": 254,
    "guest_phone": 20,
    "guest_address_line1": 255,
    "guest_address_line2": 255,
    "guest_city": 120,
    "guest_state": 120,
}


def _checkout_errors(request: HttpRequest, message: str) -> HttpResponse:
    return render(request, "checkout/partials/errors.html", {"errors": {"__all__": [message]}}, status=200)


def _carrier(site_settings=None) -> str:
    if site_settings is None:
        from core.services import get_site_settings

        site_settings = get_site_settings()
    return site_settings.shipping_carrier


def _post_office_mode(site_settings=None) -> bool:
    """India Post delivers via a post office, so checkout asks for one."""
    return _carrier(site_settings) == "indiapost"


def _get_checkout_cart(request: HttpRequest, create: bool = False):
    if request.GET.get("mode") == "cart":
        request.session["checkout_mode"] = "cart"
    if request.session.get("checkout_mode") == "buy_now":
        buy_now_cart_id = request.session.get("buy_now_cart_id")
        if buy_now_cart_id:
            from cart.models import Cart
            cart = Cart.objects.filter(pk=buy_now_cart_id).first()
            if cart:
                return cart
    if create:
        return get_or_create_cart(request=request)
    return get_cart_for_request(request=request)


@require_POST
def checkout_update_delivery_charge_view(request: HttpRequest) -> HttpResponse:
    """Update cart delivery charge if COD is selected and return updated summary."""
    cart = _get_checkout_cart(request=request, create=False)
    if not cart:
        return HttpResponse("")

    gateway_key = request.POST.get("gateway_key", "")
    request.session["checkout_gateway_key"] = gateway_key
    
    if gateway_key == "cod":
        from core.services import get_site_settings
        settings = get_site_settings()
        cart.delivery_charge = settings.cod_delivery_charge
    else:
        from decimal import Decimal
        cart.delivery_charge = Decimal("0.00")
        
    cart.save(update_fields=["delivery_charge", "updated_at"])

    from django.shortcuts import redirect
    return redirect("checkout:checkout")


@require_POST
def checkout_fix_stock_view(request: HttpRequest) -> HttpResponse:
    """Adjust cart items exceeding available stock to their maximum available stock."""
    cart = _get_checkout_cart(request=request, create=False)
    if not cart:
        return HttpResponse("")

    from cart.models import CartItem
    from cart.services import _resolve_unit_price

    items = CartItem.objects.filter(cart=cart).select_related("product", "variant")
    for item in items:
        max_stock = item.variant.stock_quantity if item.variant else item.product.stock_quantity
        if max_stock is None:
            max_stock = 0
        if max_stock > 0 and item.quantity > max_stock:
            user = (
                cart.customer_profile.user
                if (hasattr(cart, "customer_profile") and cart.customer_profile and cart.customer_profile.user_id)
                else None
            )
            try:
                unit_price = _resolve_unit_price(
                    product=item.product,
                    variant=item.variant,
                    user=user,
                    quantity=max_stock,
                )
            except Exception:
                unit_price = item.unit_price_at_add

            item.quantity = max_stock
            item.unit_price_at_add = unit_price
            item.save(update_fields=["quantity", "unit_price_at_add", "updated_at"])

    from django.shortcuts import redirect
    return redirect("checkout:checkout")


@require_GET
def checkout_view(request: HttpRequest) -> HttpResponse:
    """Multi-step checkout page with gift Order Preview partial."""
    cart = _get_checkout_cart(request=request, create=True)
    summary = get_cart_summary(cart=cart)
    if not summary.lines:
        #do not redirect,render the empty state in checkout.html
        pass

    if request.user.is_authenticated:
        from accounts.services import ensure_customer_profile_for_user
        profile = ensure_customer_profile_for_user(user=request.user)
    else:
        profile = None

    session = create_checkout_session(
        cart=cart,
        customer_profile=profile,
        session_key=request.session.session_key or "",
    )


    addresses = []
    if profile:
        if profile.default_address:
            addresses = [profile.default_address]
        else:
            saved_list = list(get_saved_addresses(customer_profile=profile, page_size=1)["results"])
            if saved_list:
                addresses = [saved_list[0]]
            
    from delivery.models import City
    active_cities = City.objects.filter(is_active=True)

    selected_gateway_key = request.session.get("checkout_gateway_key")
    if not selected_gateway_key and session.order:
        last_tx = session.order.payment_transactions.last()
        if last_tx:
            selected_gateway_key = last_tx.gateway_key

    gateways = available_gateways()
    if selected_gateway_key not in gateways:
        selected_gateway_key = None
    if not selected_gateway_key and gateways:
        selected_gateway_key = next(iter(gateways))

    from core.services import get_site_settings
    settings = get_site_settings()
        
    if selected_gateway_key == "cod":
        if cart.delivery_charge != settings.cod_delivery_charge:
            cart.delivery_charge = settings.cod_delivery_charge
            cart.save(update_fields=["delivery_charge", "updated_at"])
    else:
        from decimal import Decimal
        if cart.delivery_charge != Decimal("0.00"):
            cart.delivery_charge = Decimal("0.00")
            cart.save(update_fields=["delivery_charge", "updated_at"])

    #reload summary after potential delivery charge update
    summary = get_cart_summary(cart=cart)

    from core.models import State
    INDIAN_STATES = list(State.objects.filter(is_active=True).values_list('name', flat=True))

    from marketing.selectors import has_any_active_coupons

    member = Member.objects.filter(user=request.user).first() if request.user.is_authenticated else None
    is_buy_now = request.session.get("checkout_mode") == "buy_now"
    mpx_events = []
    if summary.lines:
        initiate_params = meta_pixel.lines_params(
            summary.lines, value=summary.grand_total, currency=cart.currency
        )
        initiate_params["checkout_type"] = "buy_now" if is_buy_now else "cart"
        mpx_events.append(meta_pixel.event("InitiateCheckout", initiate_params))
    return render(
        request,
        "checkout/checkout.html",
        {
            "mpx_events": mpx_events,
            "cart": cart,
            "summary": summary,
            "checkout_session": session,
            "addresses": addresses,
            "active_cities": active_cities,
            "indian_states": INDIAN_STATES,
            "settings": settings,
            "post_office_mode": _post_office_mode(settings),

            "payment_gateways": gateways,
            "token_quote": token_quote(member, summary) if member else None,
            "selected_gateway_key": selected_gateway_key,
            "has_active_coupons": has_any_active_coupons(),
            "is_buy_now": is_buy_now,
        },
    )


@require_http_methods(["POST"])
# Generous because many customers share one mobile network address; it stops scripted orders.
@rate_limit("place-order", limit=60, window=600)
def checkout_place_order_view(request: HttpRequest) -> HttpResponse:
    """Place order and process payment in one HTMX step."""
    form = CheckoutPaymentForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "checkout/partials/errors.html",
            {"errors": form.errors},
            status=200,
        )

    cart = _get_checkout_cart(request=request, create=False)
    if cart is None:
        raise Http404("Cart not found.")

    if request.user.is_authenticated:
        from accounts.services import ensure_customer_profile_for_user
        profile = ensure_customer_profile_for_user(user=request.user)
    else:
        profile = None

    session = create_checkout_session(cart=cart, customer_profile=profile, session_key=request.session.session_key or "")
    
    address = None
    address_form = CheckoutAddressForm(request.POST)
    if address_form.is_valid() and address_form.cleaned_data.get("address_id") and profile:
        address = get_address_by_id(
            address_id=address_form.cleaned_data["address_id"],
            customer_profile=profile,
        )
        if address:
            update_checkout_session(checkout_session=session, address=address)
            from accounts.services import set_default_address
            set_default_address(customer_profile=profile, address_id=address.pk)

    guest_name = request.POST.get("guest_name", "").strip()
    guest_email = request.POST.get("guest_email", "").strip()
    guest_phone = request.POST.get("guest_phone", "").strip()

    errors = {}
    if not guest_name:
        errors["guest_name"] = ["Name is required."]

    if not guest_email:
        errors["guest_email"] = ["Email is required."]
    else:
        if not re.match(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$", guest_email) or "@." in guest_email:
            errors["guest_email"] = ["Enter a valid email address."]
        else:
            try:
                validate_email(guest_email)
            except ValidationError:
                errors["guest_email"] = ["Enter a valid email address."]

    if not guest_phone:
        errors["guest_phone"] = ["Phone is required."]
    else:
        if not re.match(r'^[+\d\s\-()]+$', guest_phone):
            errors["guest_phone"] = ["Phone number can only contain numbers."]
        elif not normalize_indian_mobile(guest_phone):
            errors["guest_phone"] = [MOBILE_ERROR]

    if address:
        #a saved address skips the guest-field checks below, but it is what gets shipped
        if not normalize_pincode(address.pincode):
            errors["address_id"] = [
                "The PIN code on your saved address is missing or invalid. Please correct the address and try again."
            ]
    else:
        guest_address_line1 = request.POST.get("guest_address_line1", "").strip()
        guest_address_line2 = request.POST.get("guest_address_line2", "").strip()
        guest_city = request.POST.get("guest_city", "").strip()
        guest_state = request.POST.get("guest_state", "").strip()
        guest_pincode = request.POST.get("guest_pincode", "").strip()

        if not guest_address_line1:
            errors["guest_address_line1"] = ["Address Line 1 is required."]
        elif re.fullmatch(r"^\d+$", guest_address_line1):
            errors["guest_address_line1"] = ["Address cannot consist of numbers only."]
        elif re.fullmatch(r"^[^a-zA-Z0-9]+$", guest_address_line1):
            errors["guest_address_line1"] = ["Address cannot consist of special characters only."]
        elif not re.search(r"[a-zA-Z]", guest_address_line1):
            errors["guest_address_line1"] = ["Enter a valid address containing letters."]

        if _post_office_mode():
            if not guest_address_line2:
                errors["guest_address_line2"] = ["Post Office is required."]
            elif not re.search(r"[a-zA-Z]", guest_address_line2):
                errors["guest_address_line2"] = ["Enter a valid post office name."]

        if not guest_city:
            errors["guest_city"] = ["City is required."]
        elif re.fullmatch(r"^\d+$", guest_city):
            errors["guest_city"] = ["City cannot consist of numbers only."]
        elif re.fullmatch(r"^[^a-zA-Z0-9]+$", guest_city):
            errors["guest_city"] = ["City cannot consist of special characters only."]
        elif not re.search(r"[a-zA-Z]", guest_city):
            errors["guest_city"] = ["Enter a valid city containing letters."]

        if not guest_state:
            errors["guest_state"] = ["State / Province is required."]
        elif re.fullmatch(r"^\d+$", guest_state):
            errors["guest_state"] = ["State cannot consist of numbers only."]
        elif re.fullmatch(r"^[^a-zA-Z0-9]+$", guest_state):
            errors["guest_state"] = ["State cannot consist of special characters only."]
        elif not re.search(r"[a-zA-Z]", guest_state):
            errors["guest_state"] = ["Enter a valid state containing letters."]

        if not guest_pincode:
            errors["guest_pincode"] = ["PIN / Postal Code is required."]
        elif not normalize_pincode(guest_pincode):
            errors["guest_pincode"] = [PINCODE_ERROR]

    for field, limit in _FIELD_LIMITS.items():
        # Longer values would not fit the database.
        if len(request.POST.get(field, "").strip()) > limit:
            errors[field] = [f"Use at most {limit} characters."]

    if errors:
        return render(
            request,
            "checkout/partials/errors.html",
            {"errors": errors},
            status=200,
        )
    guest_phone = normalize_indian_mobile(guest_phone)

    contact = None
    if profile:
        if profile.phone != guest_phone:
            # A number typed at checkout has not been proved to be theirs.
            profile.phone = guest_phone
            profile.phone_verified = False
            profile.save(update_fields=["phone", "phone_verified", "updated_at"])
        if guest_name:
            first_name, _, last_name = guest_name.partition(" ")
            if (profile.user.first_name, profile.user.last_name) != (first_name, last_name):
                profile.user.first_name = first_name
                profile.user.last_name = last_name
                profile.user.save(update_fields=["first_name", "last_name"])
        if not address:
            from accounts.services import create_address, set_default_address

            address = Address.objects.filter(
                customer_profile=profile,
                line1=guest_address_line1,
                line2=guest_address_line2,
                city=guest_city,
                pincode=guest_pincode,
            ).first()
            if address is None:
                address = create_address(
                    customer_profile=profile,
                    label="Delivery Address",
                    line1=guest_address_line1,
                    line2=guest_address_line2,
                    city=guest_city,
                    state=guest_state,
                    pincode=guest_pincode,
                )
            elif address.state != guest_state:
                address.state = guest_state
                address.save(update_fields=["state", "updated_at"])
            set_default_address(customer_profile=profile, address_id=address.pk)
            update_checkout_session(checkout_session=session, address=address)
        if session.customer_profile_id != profile.pk:
            session.customer_profile = profile
            session.save(update_fields=["customer_profile", "updated_at"])
    else:
        # A guest is never matched to an existing account: typing someone's email must not
        # touch their profile. The details live only on the order.
        contact = {
            "name": guest_name,
            "email": guest_email.lower(),
            "phone": guest_phone,
            "label": "Delivery Address",
            "line1": guest_address_line1,
            "line2": guest_address_line2,
            "city": guest_city,
            "state": guest_state,
            "pincode": guest_pincode,
        }
        if session.address_id:
            session.address = None
            session.save(update_fields=["address", "updated_at"])

    delivery_form = CheckoutDeliveryForm(request.POST)
    if delivery_form.is_valid():
        update_checkout_session(
            checkout_session=session,
            delivery_date=delivery_form.cleaned_data.get("delivery_date"),
        )
        
    gateway_key = form.cleaned_data["gateway_key"]
    if gateway_key == "cod":
        from core.services import get_site_settings
        settings = get_site_settings()
        if cart.delivery_charge != settings.cod_delivery_charge:
            cart.delivery_charge = settings.cod_delivery_charge
            cart.save(update_fields=["delivery_charge", "updated_at"])
    else:
        from decimal import Decimal
        if cart.delivery_charge != Decimal("0.00"):
            cart.delivery_charge = Decimal("0.00")
            cart.save(update_fields=["delivery_charge", "updated_at"])

    from cart.selectors import get_cart_summary
    summary = get_cart_summary(cart=cart)
    if summary.has_stock_issues:
        from django.utils.translation import gettext as _
        is_buy_now = request.session.get("checkout_mode") == "buy_now"
        msg = _("This item just went out of stock or quantity exceeds available stock. Please review your order summary.") if is_buy_now else _("Some items in your cart are out of stock. Please review your order summary to adjust them.")
        response = render(
            request,
            "checkout/partials/errors.html",
            {"errors": {"__all__": [msg]}},
            status=200,
        )
        response["HX-Trigger"] = "stockChanged"
        return response

    try:
        token_units = int(request.POST.get("token_units") or 0)
    except ValueError:
        token_units = -1

    try:
        order = place_order(
            checkout_session_id=session.pk,
            idempotency_key=form.cleaned_data["idempotency_key"],
            gateway_key=gateway_key,
            customer_profile=profile,
            is_guest_checkout=not request.user.is_authenticated,
            contact=contact,
            buyer_user=request.user,
            referral_code=request.session.get("referral_code", ""),
            token_units=token_units,
        )
    except (InsufficientStockError, CheckoutSessionError, InvalidCouponError, BusinessError) as exc:
        return _checkout_errors(request, str(exc))

    remember_order(request, order)

    if meta_pixel.is_enabled():
        #stored on the order so a webhook-confirmed payment (no browser in the request) can
        #still send fbp/fbc/IP/UA to the Conversions API, and so Purchase carries checkout_type
        tracking = meta_pixel.capture_tracking_context(
            request,
            checkout_type="buy_now" if request.session.get("checkout_mode") == "buy_now" else "cart",
        )
        tracking["source_url"] = request.build_absolute_uri(
            reverse("checkout:confirmation", kwargs={"order_id": order.pk})
        )
        order.invoice_details = {**(order.invoice_details or {}), "meta_tracking": tracking}
        order.save(update_fields=["invoice_details", "updated_at"])

    if order.payment_state != PaymentState.CAPTURED:
        try:
            process_payment(order=order, gateway_key=gateway_key, payment_data={})
        except BusinessError as exc:
            return _checkout_errors(request, exc.message)

    if gateway_key.startswith("razorpay"):
        pay_url = reverse("checkout:razorpay-pay", kwargs={"order_id": order.pk})
        if request.headers.get("HX-Request"):
            response = HttpResponse()
            response["HX-Redirect"] = pay_url
            return response
        return redirect(pay_url)

    confirmation_url = reverse("checkout:confirmation", kwargs={"order_id": order.pk})
    if request.headers.get("HX-Request"):
        response = HttpResponse()
        response["HX-Redirect"] = confirmation_url
        return response
    return redirect(confirmation_url)


@require_GET
def checkout_confirmation_view(request: HttpRequest, order_id: int) -> HttpResponse:
    """Order confirmation page, visible only to the buyer."""
    request.session["checkout_mode"] = "cart"
    order = get_viewable_order(request, order_id)
    # Purchase is reported only for a real sale (order.success_at).
    purchase_event = meta_pixel.purchase_page_event(order)
    return render(
        request,
        "checkout/confirmation_page.html",
        {"order": order, "mpx_events": [purchase_event] if purchase_event else []},
    )


_PREFILL = {
    "razorpay_upi": ("upi", "UPI"),
    "razorpay_card": ("card", "Credit/Debit Card"),
    "razorpay_netbanking": ("netbanking", "Net Banking"),
    "razorpay_wallet": ("wallet", "Wallet"),
}


@never_cache
@require_GET
def razorpay_pay_view(request: HttpRequest, order_id: int) -> HttpResponse:
    """Open Razorpay Checkout for an unpaid order."""
    order = get_viewable_order(request, order_id)
    payment_tx = (
        PaymentTransaction.objects.filter(
            order=order, gateway_key__startswith="razorpay", external_intent_id__startswith="order_"
        )
        .order_by("-id")
        .first()
    )
    if order.order_status != OrderStatus.CHECKOUT_PENDING or payment_tx is None or not razorpay.is_configured():
        return redirect("checkout:checkout")

    snapshot = order.delivery_address_snapshot or {}
    prefill_method, method_name = _PREFILL.get(payment_tx.gateway_key, ("", "Online payment"))
    pending_params = meta_pixel.order_params(order)
    pending_params["payment_method"] = "online"
    pending_params["payment_gateway"] = payment_tx.gateway_key
    return render(
        request,
        "checkout/razorpay_pay.html",
        {
            "mpx_events": [meta_pixel.event("OnlinePaymentStarted", pending_params, custom=True)],
            "mpx_failure_params": pending_params,
            "order": order,
            "razorpay_key_id": razorpay.public_key_id(),
            "razorpay_order_id": payment_tx.external_intent_id,
            "amount_in_paise": to_paise(payment_tx.amount),
            "currency_code": payment_tx.currency.code,
            "customer_name": snapshot.get("name", ""),
            "customer_email": snapshot.get("email", ""),
            "customer_phone": snapshot.get("phone", ""),
            "callback_url": request.build_absolute_uri(reverse("checkout:razorpay-callback")),
            "cancel_url": request.build_absolute_uri(reverse("checkout:checkout")),
            "prefill_method": prefill_method,
            "payment_method_name": method_name,
        },
    )


@csrf_exempt
@require_http_methods(["POST"])
def razorpay_callback_view(request: HttpRequest) -> HttpResponse:
    """
    The browser's POST back from Razorpay.

    This is a cross-site request, so the session cookie is absent and the session must not be
    written. Only the signed Razorpay order id identifies the order.
    """
    tx, outcome = verify_checkout_return(
        razorpay_order_id=request.POST.get("razorpay_order_id", ""),
        payment_id=request.POST.get("razorpay_payment_id", ""),
        signature=request.POST.get("razorpay_signature", ""),
    )
    if outcome in ("paid", "pending"):
        url = reverse("checkout:confirmation", kwargs={"order_id": tx.order_id})
        return redirect(f"{url}?t={access_token(tx.order)}")
    if tx is not None and request.session.session_key:
        params = meta_pixel.order_params(tx.order)
        params.update(payment_method="online", failure_reason=outcome)
        meta_pixel.queue_event(request, "PaymentFailed", params, custom=True)
    return redirect("checkout:checkout")


def _coupon_refused(request: HttpRequest) -> HttpResponse:
    from django.contrib import messages

    messages.error(request, TOO_MANY_REQUESTS)
    return redirect("checkout:checkout")


@require_POST
@rate_limit("coupon", limit=60, window=600, on_refuse=_coupon_refused)
def checkout_coupon_apply_view(request: HttpRequest) -> HttpResponse:
    """Validate and apply a coupon code from checkout."""
    from cart.forms import CartCouponForm
    from cart.services import apply_coupon
    from marketing.exceptions import InvalidCouponError
    from django.contrib import messages
    from django.utils.translation import gettext as _

    form = CartCouponForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Enter a valid coupon code."))
        return redirect("checkout:checkout")

    cart = _get_checkout_cart(request=request, create=False)
    if cart is None:
        raise Http404("Cart not found.")

    try:
        apply_coupon(cart=cart, code=form.cleaned_data["code"])
        messages.success(request, _("Coupon applied successfully!"))
    except InvalidCouponError as exc:
        messages.error(request, str(exc))

    return redirect("checkout:checkout")


@require_POST
def checkout_coupon_remove_view(request: HttpRequest) -> HttpResponse:
    """Remove any applied coupon from the cart from checkout."""
    from cart.services import remove_coupon
    from django.contrib import messages
    from django.utils.translation import gettext as _
    
    cart = _get_checkout_cart(request=request, create=False)
    if cart:
        remove_coupon(cart=cart)
        messages.success(request, _("Coupon removed."))
    return redirect("checkout:checkout")
