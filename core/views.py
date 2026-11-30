"""HTTP views for the core app; thin request parsing delegating to selectors/services."""

from __future__ import annotations

import logging
import secrets

import threading
from core.redirects import home_url, safe_next
from core.branding import brand_logo_url, brand_name, titled
from django.urls import reverse
from django.core.mail import EmailMessage
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST
from django.contrib import messages
from django.shortcuts import get_object_or_404

from core import meta_pixel
from core.caching import guard_cache
from core.forms import ContactInquiryForm
from core.page_rerender import is_htmx_request, rerender_app_shell
from core.seo import seo_context
from core.services import get_site_settings
from core.tasks import WORKER_HEARTBEAT_KEY

logger = logging.getLogger(__name__)


def health_view(request: HttpRequest) -> HttpResponse:
    """Liveness: the process answers. Dependencies are checked by ``readiness_view``."""
    return HttpResponse("ok", content_type="text/plain")


@never_cache
@require_GET
def landing_view(request: HttpRequest) -> HttpResponse:
    """The front door: the signed-in person's dashboard, otherwise sign-in."""
    return redirect(home_url(request.user))


@require_GET
def manifest_view(request: HttpRequest) -> JsonResponse:
    """Install details for phones, using the name and logo the administrator set."""
    name, logo = brand_name(), brand_logo_url()
    icon = {"src": logo, "sizes": "any", "purpose": "any"}
    if logo.endswith(".svg"):
        icon["type"] = "image/svg+xml"
    return JsonResponse(
        {
            "name": name,
            "short_name": name[:12].strip(),
            "start_url": reverse("home"),
            "scope": "/",
            "display": "standalone",
            "background_color": "#F5F7F5",
            "theme_color": "#174C3C",
            "icons": [icon],
        },
        content_type="application/manifest+json",
    )


def _check_database() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()


def _check_cache() -> None:
    key = f"readiness:{secrets.token_hex(8)}"
    guard_cache.set(key, "1", 10)
    if guard_cache.get(key) != "1":
        raise RuntimeError("the cache did not return the value just written")
    guard_cache.delete(key)


@never_cache
def readiness_view(request: HttpRequest) -> JsonResponse:
    """Readiness: 200 only when the database and cache work. Failures name the part, nothing more."""
    checks = {}
    for name, probe in (("database", _check_database), ("cache", _check_cache)):
        try:
            probe()
            checks[name] = "ok"
        except Exception:
            logger.exception("Readiness check failed: %s", name)
            checks[name] = "failed"
    ready = all(value == "ok" for value in checks.values())
    # Reported but not required: pages keep working while the worker restarts, and its work waits
    # in the outbox. Alert on "not_seen" separately.
    if checks["cache"] == "ok":
        checks["background_worker"] = "ok" if cache.get(WORKER_HEARTBEAT_KEY) else "not_seen"
    return JsonResponse({"status": "ok" if ready else "unavailable", "checks": checks}, status=200 if ready else 503)


@require_GET
def about_us_view(request: HttpRequest) -> HttpResponse:
    """Render the static About Us page."""
    context = seo_context(
        request=request,
        title=titled(_("About Us")),
        description=_("Learn more about us and the products we sell."),
    )
    return render(request, "core/about_us.html", context)


@require_GET
def privacy_policy_view(request: HttpRequest) -> HttpResponse:
    """Render the static Privacy Policy page."""
    context = seo_context(
        request=request,
        title=titled(_("Privacy Policy")),
        description=_("How we collect, use and protect your data."),
    )
    return render(request, "core/privacy_policy.html", context)


@require_GET
def shipping_policy_view(request: HttpRequest) -> HttpResponse:
    """Render the static Shipping Policy page."""
    context = seo_context(
        request=request,
        title=titled(_("Shipping Policy")),
        description=_("Processing times, delivery estimates and shipping charges."),
    )
    return render(request, "core/shipping_policy.html", context)


@require_GET
def terms_of_service_view(request: HttpRequest) -> HttpResponse:
    """Render the static Terms of Service page."""
    context = seo_context(
        request=request,
        title=titled(_("Terms of Service")),
        description=_("The terms that govern your use of this store."),
    )
    return render(request, "core/terms_of_service.html", context)


@require_GET
def refund_policy_view(request: HttpRequest) -> HttpResponse:
    """Render the static Refund Policy page."""
    context = seo_context(
        request=request,
        title=titled(_("Refund Policy")),
        description=_("Our return and refund policy."),
    )
    return render(request, "core/refund_policy.html", context)


@require_GET
def contact_us_view(request: HttpRequest) -> HttpResponse:
    """Render the static Contact Us page with a contact form."""
    import time

    form = ContactInquiryForm()
    if request.user.is_authenticated:
        form.initial["name"] = request.user.get_full_name() or request.user.email
        form.initial["email"] = request.user.email

    context = seo_context(
        request=request,
        title=titled(_("Contact Us")),
        description=_("Get in touch with customer support."),
    )
    context["form"] = form
    context["captcha_bust"] = int(time.time() * 1000)
    return render(request, "core/contact_us.html", context)


@require_POST
def submit_inquiry_view(request: HttpRequest) -> HttpResponse:
    """Handle contact form submissions."""
    from django.core.exceptions import ValidationError

    from core import image_captcha

    form = ContactInquiryForm(request.POST)
    if form.is_valid():
        try:
            image_captcha.verify_answer(
                request,
                image_captcha.extract_image_captcha_value(request),
                scope="contact",
                ip_address=request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip() or request.META.get("REMOTE_ADDR", ""),
            )
        except ValidationError as exc:
            msg = exc.messages[0] if getattr(exc, "messages", None) else str(exc)
            messages.error(request, msg)
            return redirect(safe_next(request, request.META.get("HTTP_REFERER"), reverse("core:contact-us")))

        inquiry = form.save()
        meta_pixel.queue_event(request, "Contact", {"contact_type": "inquiry"})

        site_settings = get_site_settings()
        
        #dispatch background email to vendor
        if site_settings.vendor_email:
            subject = f"New Inquiry from {inquiry.name}"
            message = (
                f"Name: {inquiry.name}\n"
                f"Email: {inquiry.email}\n"
                f"Message:\n{inquiry.message}"
            )
            
            def send_bg_email():
                #display name as the user, but actual sender as SMTP mail
                from_email_str = f'"{inquiry.name}" <{settings.DEFAULT_FROM_EMAIL}>'
                
                msg = EmailMessage(
                    subject=subject,
                    body=message,
                    from_email=from_email_str,
                    to=[site_settings.vendor_email],
                    reply_to=[inquiry.email]
                )
                try:
                    msg.send(fail_silently=True)
                except Exception:
                    pass
            threading.Thread(target=send_bg_email, daemon=True).start()

        messages.success(request, _("Your message has been sent successfully. We will get back to you soon."))
    else:
        messages.error(request, _("There was an error sending your message. Please check the form and try again."))
    
    return redirect(safe_next(request, request.META.get("HTTP_REFERER"), reverse("core:contact-us")))


@require_GET
def faq_view(request: HttpRequest) -> HttpResponse:
    """Render the static FAQ page."""
    context = seo_context(
        request=request,
        title=titled(_("FAQ")),
        description=_("Frequently asked questions about ordering, delivery and payments."),
    )
    
    from cms.models import FAQItem
    context["faqs"] = FAQItem.objects.filter(is_published=True)
    
    return render(request, "core/faq.html", context)


@require_GET
def blog_view(request: HttpRequest) -> HttpResponse:
    """Render the storefront blog page."""
    context = seo_context(
        request=request,
        title=titled(_("Blog")),
        description=_("Read our latest news and mobile technology articles."),
    )
    from cms.models import BlogPost
    context["blogs"] = BlogPost.objects.filter(is_published=True)
    return render(request, "core/blog.html", context)


@require_GET
def page_view(request: HttpRequest, slug: str) -> HttpResponse:
    """Render a dynamic storefront CMS page."""
    from cms.models import Page
    page = get_object_or_404(Page, slug=slug, is_published=True)
    
    context = seo_context(
        request=request,
        title=titled(page.title),
        description=page.meta_description or page.title,
    )
    context["page"] = page
    return render(request, "core/page.html", context)


@require_POST
def set_currency_view(request: HttpRequest) -> HttpResponse:
    """Persist currency code to session."""
    code = request.POST.get("currency")
    if not code:
        from core.selectors import get_default_currency
        default_curr = get_default_currency()
        code = default_curr.code if default_curr else "AED"
    request.session["storefront_currency"] = code

    if not is_htmx_request(request):
        return redirect(safe_next(request, request.META.get("HTTP_REFERER"), reverse("cms:homepage")))

    return rerender_app_shell(request)


@require_POST
def set_country_view(request: HttpRequest) -> HttpResponse:
    """Persist the delivery country choice to session."""
    code = request.POST.get("country", "").strip().upper()
    request.session["storefront_country"] = code

    if not is_htmx_request(request):
        return redirect(safe_next(request, request.META.get("HTTP_REFERER"), reverse("cms:homepage")))

    return rerender_app_shell(request)


from django.core.exceptions import ValidationError
from django.views import View

from core import image_captcha

def get_client_ip(request: HttpRequest) -> str:
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        ip = x_forwarded_for.split(',')[0].strip()
    else:
        ip = request.META.get('REMOTE_ADDR', '')
    return ip

class ImageCaptchaImageView(View):
    """GET /captcha/<scope>.png — issue scoped image CAPTCHA into session."""

    http_method_names = ['get']

    def get(self, request, scope: str, *args, **kwargs):
        try:
            scope = image_captcha.normalize_scope(scope)
        except ValidationError:
            return HttpResponse('Not found', status=404, content_type='text/plain')

        ip_address = get_client_ip(request)
        if image_captcha.is_ip_locked(ip_address, scope):
            return HttpResponse(image_captcha.MSG_IP_LOCKED, status=429, content_type='text/plain')

        code = image_captcha.issue_captcha(request, scope)
        png = image_captcha.render_png(code)
        response = HttpResponse(png, content_type='image/png')
        response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response['Pragma'] = 'no-cache'
        return response
