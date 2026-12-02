"""HTTP views for the catalog app; thin request parsing delegating to selectors/services."""

from __future__ import annotations

import json

from core.redirects import safe_next
from core.branding import brand_name, titled
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_GET, require_POST
from django.contrib.auth.decorators import login_required
from django.contrib import messages

from catalog.models import Product

from catalog.selectors import (
    get_category_by_slug,
    get_plp_filter_options,
    get_plp_products,
    get_product_detail,
    get_related_products,
    get_search_suggestions,
    get_variant_price,
    record_product_view,
)
from core import meta_pixel
from core.params import to_int
from core.seo import build_plp_canonical_url, build_product_json_ld, resolve_meta_title, seo_context


def _parse_plp_filters(request: HttpRequest) -> dict:
    """Parse shareable PLP filter query params into a selector filter dict."""
    filters: dict = {}
    # Anything that is not a positive number is ignored rather than crashing the page.
    category_id = to_int(request.GET.get("category"))
    subcategory_id = to_int(request.GET.get("subcategory"))
    if subcategory_id:
        filters["category_id"] = subcategory_id
        filters["subcategory_id"] = subcategory_id
        if category_id:
            filters["parent_category_id"] = category_id
    elif category_id:
        filters["category_id"] = category_id
    for name in ("occasion", "brand", "recipient"):
        if value := to_int(request.GET.get(name)):
            filters[f"{name}_id"] = value

    if color := request.GET.get("color"):
        filters["color"] = color
    if request.GET.get("featured") == "1":
        filters["featured"] = True
    if request.GET.get("bestseller") == "1":
        filters["bestseller"] = True
    if request.GET.get("new_arrival") == "1":
        filters["new_arrival"] = True
    if request.GET.get("in_stock") == "1":
        filters["in_stock"] = True
    if min_price := to_int(request.GET.get("min_price")):
        filters["min_price"] = str(min_price)
    if max_price := to_int(request.GET.get("max_price")):
        filters["max_price"] = str(max_price)
    return filters


def _plp_pixel_events(*, request: HttpRequest, plp_data: dict, active_cat) -> list[dict]:
    """ViewCategory for a listing; Search when the header search box sent ``?q=``."""
    products = plp_data["results"]
    prices = plp_data["display_prices"]
    content_ids = [meta_pixel.content_id(p) for p in products]
    base = {
        "content_type": "product",
        "content_ids": content_ids,
        "currency": meta_pixel.currency_code(),
        "num_results": plp_data["total_count"],
    }
    events = []
    query = request.GET.get("q", "").strip()
    if query:
        events.append(meta_pixel.event("Search", {**base, "search_string": query[:100]}))
    category_params = {
        **base,
        "content_category": active_cat.name if active_cat else "All products",
        "category_id": active_cat.pk if active_cat else "",
        "value": float(sum(prices.get(p.pk, 0) for p in products)),
    }
    events.append(meta_pixel.event("ViewCategory", category_params, custom=True))
    return events


@require_GET
def plp_view(request: HttpRequest, category_slug: str | None = None) -> HttpResponse:
    """Product listing page with HTMX partial support for the product grid."""
    filters = _parse_plp_filters(request)
    category = None
    if category_slug:
        category = get_category_by_slug(slug=category_slug)
        if category is None:
            raise Http404("Category not found")

        if not filters.get("subcategory_id"):
            filters["category_id"] = category.pk

    resolved_cat = category
    if not resolved_cat and (cat_id := filters.get("category_id")):
        from catalog.models import Category

        resolved_cat = Category.objects.filter(pk=cat_id, is_active=True).first()

    subcategories = []
    if resolved_cat:
        if resolved_cat.parent_id:
            subcategories = list(resolved_cat.parent.children.filter(is_active=True))
            filters["subcategory_id"] = resolved_cat.pk
            filters["parent_category_id"] = resolved_cat.parent_id
        else:
            subcategories = list(resolved_cat.children.filter(is_active=True))
            filters["parent_category_id"] = resolved_cat.pk

    sort = request.GET.get("sort", "newest")
    page = to_int(request.GET.get("page"), 1)
    plp_data = get_plp_products(filters=filters, sort=sort, page=page, user=request.user)
    filter_options = get_plp_filter_options()

    active_cat = resolved_cat if resolved_cat else None
    title = (
        resolve_meta_title(obj=active_cat, fallback=titled("Shop All"))
        if active_cat
        else titled("Shop All")
    )
    description = (
        f"Browse {active_cat.name} at {brand_name()}."
        if active_cat
        else f"Browse the {brand_name()} catalogue."
    )

    context = seo_context(
        request=request,
        obj=active_cat,
        title=titled(title),
        description=description,
        canonical_url=build_plp_canonical_url(request=request, category_slug=category_slug),
    )
    context.update(
        {
            "plp": plp_data,
            "filters": filters,
            "sort": sort,
            "categories": filter_options["categories"],
            "brands": filter_options["brands"],
            "subcategories": subcategories,
            "subcategories_map": filter_options.get("subcategories_map", {}),
            "active_category": active_cat,
        }
    )

    #the HTMX grid partial (filters / pagination) is not a new page view
    is_grid_partial = request.headers.get("HX-Request") and not request.headers.get("HX-History-Restore-Request")
    if not is_grid_partial:
        context["mpx_events"] = _plp_pixel_events(
            request=request, plp_data=plp_data, active_cat=active_cat
        )

    if request.headers.get("HX-Request") and not request.headers.get("HX-History-Restore-Request"):
        response = render(request, "catalog/partials/product_grid.html", context)
        response["HX-Push-Url"] = request.get_full_path()
    else:
        response = render(request, "catalog/plp.html", context)
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response["Pragma"] = "no-cache"
    return response


@require_GET
def pdp_view(request: HttpRequest, slug: str) -> HttpResponse:
    """Product detail page with gallery, variants, reviews, and delivery estimate."""
    product = get_product_detail(slug=slug)
    if product is None:
        raise Http404("Product not found")

    viewer_key = request.session.session_key or request.user.pk
    if viewer_key:  # visitors with nothing to tell them apart would share one history
        record_product_view(viewer_key=str(viewer_key), product_id=product.pk)


    from core.services import get_site_settings

    site_settings = get_site_settings()

    from cart.models import CartItem
    from cart.selectors import get_cart_for_request

    cart = get_cart_for_request(request=request)
    variant_id = request.GET.get("variant_id")
    target_variant = None
    if variant_id and variant_id.isdigit():
        target_variant = product.variants.filter(pk=int(variant_id)).first()
    else:
        target_variant = product.display_variant

    cart_item = None
    if cart:
        if target_variant:
            cart_item = CartItem.objects.filter(cart=cart, product=product, variant=target_variant).first()
        else:
            cart_item = CartItem.objects.filter(cart=cart, product=product, variant__isnull=True).first()

    quantity = cart_item.quantity if cart_item else 1
    price_data = get_variant_price(product_id=product.pk, variant_id=target_variant.pk if target_variant else None, user=request.user, quantity=quantity)

    reviews = getattr(product, "approved_reviews", [])
    review_count = len(reviews)
    average_rating = None
    if review_count:
        average_rating = sum(r.rating for r in reviews) / review_count

    product.review_count = review_count
    product.average_rating = average_rating

    from cart.selectors import get_wishlist_product_ids

    is_in_wishlist = product.pk in get_wishlist_product_ids(request=request)

    from catalog.services import has_delivered_purchase

    has_delivered_order = (
        request.user.is_authenticated
        and hasattr(request.user, "customer_profile")
        and has_delivered_purchase(product=product, customer=request.user.customer_profile)
    )

    context = seo_context(
        request=request,
        obj=product,
        title=titled(product.name),
        description=f"{product.name} from {brand_name()}",
    )
    context["mpx_events"] = [
        meta_pixel.event(
            "ViewContent",
            meta_pixel.product_params(
                product, price=price_data["price"], variant=target_variant
            ),
        )
    ]
    context.update(
        {
            "product": product,
            "price_data": price_data,

            "whatsapp_number": site_settings.whatsapp_number,
            "selected_variant_id": target_variant.pk if target_variant else "",
            "target_variant": target_variant,
            "is_in_wishlist": is_in_wishlist,
            "related_products": get_related_products(product=product, user=request.user),
            "has_delivered_order": has_delivered_order,
            "product_json_ld": json.dumps(
                build_product_json_ld(
                    product=product,
                    price=price_data["price"],
                    request=request,
                    average_rating=average_rating,
                    review_count=review_count,
                )
            ),
        }
    )
    response = render(request, "catalog/pdp.html", context)
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response["Pragma"] = "no-cache"
    return response


@require_GET
def search_suggestions_view(request: HttpRequest) -> HttpResponse:
    """HTMX live search suggestions partial."""
    query = request.GET.get("q", "").strip()
    if len(query) < 2:
        response = render(
            request,
            "catalog/partials/search_suggestions.html",
            {
                "products": [],
                "brands": [],
                "categories": [],
                "equipment_types": [],
                "query": "",
            },
        )
        response.content = response.content.strip()
        return response
    suggestions = get_search_suggestions(query=query)
    context = {
        "products": suggestions.get("products", []),
        "brands": suggestions.get("brands", []),
        "categories": suggestions.get("categories", []),
        "equipment_types": suggestions.get("equipment_types", []),
        "query": query,
    }
    response = render(
        request,
        "catalog/partials/search_suggestions.html",
        context,
    )
    response.content = response.content.strip()
    return response


@require_GET
def variant_price_view(request: HttpRequest, product_id: int) -> JsonResponse:
    """JSON endpoint for variant price updates on PDP."""
    quantity = max(to_int(request.GET.get("quantity"), 1), 1)
    parsed_variant = to_int(request.GET.get("variant_id")) or None
    try:
        data = get_variant_price(product_id=product_id, variant_id=parsed_variant, user=request.user, quantity=quantity)
    except Product.DoesNotExist:
        raise Http404("Product not found")
    
    from core.selectors import get_display_currency
    from core.templatetags.storefront_tags import money_label

    display_currency = get_display_currency(request)
    if "price" in data:
        data["formatted_price"] = money_label(data["price"], display_currency)
    if data.get("mrp"):
        data["formatted_mrp"] = money_label(data["mrp"], display_currency)
    if data.get("original_price"):
        data["formatted_original_price"] = money_label(data["original_price"], display_currency)

    return JsonResponse(data)


@require_GET
def rental_list_view(request: HttpRequest) -> HttpResponse:
    from catalog.selectors import _primary_image_prefetch, PLP_CARD_FIELDS
    products = (
        Product.objects.filter(is_active=True, is_rental=True, show_rental_storefront=True)
        .select_related("category", "brand")
        .prefetch_related(_primary_image_prefetch())
        .only(*PLP_CARD_FIELDS)
    )
    return render(request, "catalog/rentals.html", {"products": list(products)})

@require_POST
@login_required
def submit_review_view(request, product_id: int):
    """Handle product review submission from the customer order details page."""
    product = get_object_or_404(Product, pk=product_id, is_active=True)
    from catalog.forms import ReviewSubmissionForm
    form = ReviewSubmissionForm(request.POST)

    if not hasattr(request.user, "customer_profile"):
        messages.error(request, "Only customers can submit reviews.")
        return redirect(safe_next(request, request.META.get('HTTP_REFERER'), '/'))

    from catalog.services import review_refusal

    # "Verified purchase" is a claim shown to other buyers, so it is checked here.
    refusal = review_refusal(product=product, customer=request.user.customer_profile)
    if refusal:
        messages.error(request, refusal)
        return redirect(safe_next(request, request.META.get('HTTP_REFERER'), '/'))

    if form.is_valid():
        from catalog.services import submit_review
        submit_review(
            product=product,
            customer=request.user.customer_profile,
            rating=form.cleaned_data["rating"],
            title=form.cleaned_data["title"],
            body=form.cleaned_data["body"],
            is_verified_purchase=True,
        )
        messages.success(request, "Thank you for your valuable review!")
    else:
        messages.error(request, "There was an error with your review submission. Please check your inputs.")
        
    return redirect(safe_next(request, request.META.get('HTTP_REFERER'), '/'))
