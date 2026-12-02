"""Settings (site singleton) and read-only payments views."""

from __future__ import annotations

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from audit import services as audit
from core.models import SiteSettings
from dashboard import forms
from dashboard.access import dashboard_required
from dashboard.views.catalog import _style
from payments.models import PaymentStatus, PaymentTransaction


_CREDENTIAL_WORDS = ("token", "key", "secret", "password", "credential", "salt", "signature")


def _logged_value(name: str, value):
    """What the audit trail keeps of a setting: its value, unless it looks like a credential."""
    if any(word in name.lower() for word in _CREDENTIAL_WORDS):
        return "[set]" if value else "[empty]"
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


@dashboard_required(permission="settings_manage")
@require_http_methods(["GET", "POST"])
def settings_view(request: HttpRequest) -> HttpResponse:
    """Edit the SiteSettings singleton (pk forced to 1 on save)."""
    instance = SiteSettings.objects.first()
    if request.method == "POST":
        form = forms.SiteSettingsForm(request.POST, request.FILES, instance=instance)
        reason = request.POST.get("reason", "").strip()[:300]
        if form.is_valid() and not reason:
            messages.error(request, "Give a reason for the change. It is saved in the audit trail.")
        elif form.is_valid():
            changed = list(form.changed_data)
            before = {name: _logged_value(name, form.initial.get(name)) for name in changed}
            form.save()
            audit.record(
                action="settings.updated",
                entity=form.instance,
                before=before,
                after={name: _logged_value(name, form.cleaned_data.get(name)) for name in changed},
                reason=reason,
                request=request,
            )
            messages.success(request, "Settings saved.")
            return redirect("dashboard:settings")
    else:
        form = forms.SiteSettingsForm(instance=instance)
    _style(form)
    return render(
        request,
        "dashboard/settings.html",
        {"nav_section": "settings", "page_title": "Settings", "form": form},
    )


@dashboard_required(permission="payments_view")
@require_http_methods(["GET"])
def payment_list(request: HttpRequest) -> HttpResponse:
    """Read-only list of payment transactions."""
    qs = PaymentTransaction.objects.select_related("order", "currency").order_by("-created_at")
    status = request.GET.get("status", "").strip()
    if status:
        qs = qs.filter(status=status)
    query = request.GET.get("q", "").strip()
    if query:
        qs = qs.filter(order__order_number__icontains=query)

    paginator = Paginator(qs, 25)
    page_obj = paginator.get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)

    return render(
        request,
        "dashboard/payments/list.html",
        {
            "nav_section": "payments",
            "page_title": "Payments",
            "page_obj": page_obj,
            "objects": page_obj.object_list,
            "statuses": PaymentStatus.choices,
            "current_status": status,
            "search_query": query,
            "querystring": params.urlencode(),
        },
    )
