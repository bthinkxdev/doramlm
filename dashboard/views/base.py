"""Reusable generic CRUD views for the admin dashboard.

These thin generic views keep every management screen consistent while letting
each entity declare only its columns, form, and URL naming. Reads stay in the
ORM/selectors, writes go through Django ``ModelForm`` (or app services where a
screen overrides ``form_valid``).
"""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from audit import services as audit
from dashboard.access import DashboardAccessMixin


class DashboardContextMixin(DashboardAccessMixin):
    """Common chrome context (title, active nav, breadcrumbs)."""

    nav_section: str = ""
    page_title: str = ""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["nav_section"] = self.nav_section
        context["page_title"] = self.page_title
        return context


class DashboardListView(DashboardContextMixin, ListView):
    """Generic paginated, searchable list screen."""

    template_name = "dashboard/crud/list.html"
    paginate_by = 25
    context_object_name = "objects"

    columns: list[dict] = []
    search_fields: list[str] = []
    select_related: list[str] = []
    prefetch_related: list[str] = []
    url_basename: str = ""
    singular_name: str = ""
    plural_name: str = ""
    can_create: bool = True
    can_view: bool = False
    can_edit: bool = True
    can_delete: bool = True
    filter_by_active_status: bool = False
    filter_by_featured_status: bool = False
    default_ordering: list[str] = ["-pk"]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.select_related:
            qs = qs.select_related(*self.select_related)
        if self.prefetch_related:
            qs = qs.prefetch_related(*self.prefetch_related)
        query = self.request.GET.get("q", "").strip()
        if query and self.search_fields:
            filters = Q()
            for field in self.search_fields:
                filters |= Q(**{f"{field}__icontains": query})
            qs = qs.filter(filters)
            
        if self.filter_by_active_status:
            status_filter = self.request.GET.get("status", "")
            if status_filter == "active":
                qs = qs.filter(is_active=True)
            elif status_filter == "inactive":
                qs = qs.filter(is_active=False)
                
        if self.filter_by_featured_status:
            featured_filter = self.request.GET.get("featured", "")
            if featured_filter == "yes":
                qs = qs.filter(is_featured=True)
            elif featured_filter == "no":
                qs = qs.filter(is_featured=False)
                
        if not qs.ordered:
            qs = qs.order_by(*self.default_ordering)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["columns"] = self.columns
        context["url_basename"] = self.url_basename
        context["singular_name"] = self.singular_name or self.model._meta.verbose_name.title()
        context["plural_name"] = self.plural_name or self.model._meta.verbose_name_plural.title()
        context["search_query"] = self.request.GET.get("q", "")
        context["searchable"] = bool(self.search_fields)
        context["filter_by_active_status"] = self.filter_by_active_status
        context["current_status"] = self.request.GET.get("status", "")
        context["filter_by_featured_status"] = self.filter_by_featured_status
        context["current_featured"] = self.request.GET.get("featured", "")
        context["can_create"] = self.can_create
        context["can_view"] = self.can_view
        context["can_edit"] = self.can_edit
        context["can_delete"] = self.can_delete
        if self.can_create and self.url_basename:
            context["create_url"] = reverse(f"dashboard:{self.url_basename}-create")
        params = self.request.GET.copy()
        params.pop("page", None)
        context["querystring"] = params.urlencode()
        return context


class _FormStyleMixin:
    """Apply Bootstrap classes to plain ModelForm widgets at render time."""

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        for field in form.fields.values():
            widget = field.widget
            css = widget.attrs.get("class", "")
            name = widget.__class__.__name__.lower()
            if "checkbox" in name:
                widget.attrs["class"] = (css + " form-check-input").strip()
            elif "select" in name:
                widget.attrs["class"] = (css + " form-select").strip()
            else:
                widget.attrs["class"] = (css + " form-control").strip()
        return form


REASON_FIELD = "reason"


def reason_field() -> forms.CharField:
    return forms.CharField(
        label="Reason for this change",
        max_length=300,
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
        help_text="Required. It is saved with what changed, who changed it and when, and cannot be edited later.",
    )


class _AuditedSaveMixin:
    """Record what a create or edit screen changed, in the same transaction as the change."""

    @transaction.atomic
    def form_valid(self, form):
        created = form.instance.pk is None
        fields = [name for name in form.fields if name != REASON_FIELD]
        changed = fields if created else [name for name in form.changed_data if name != REASON_FIELD]
        before = None if created else {name: form.initial.get(name) for name in changed}
        response = super().form_valid(form)
        audit.record(
            action=f"store.{self.object._meta.model_name}_{'created' if created else 'updated'}",
            entity=self.object,
            before=before,
            after={name: form.cleaned_data.get(name) for name in changed},
            reason=form.cleaned_data.get(REASON_FIELD, ""),
            request=self.request,
        )
        return response


class _AuditedDeleteMixin:
    @transaction.atomic
    def form_valid(self, form):
        reason = self.request.POST.get(REASON_FIELD, "").strip()  # DashboardDeleteView.post has already insisted on one
        name, identifier = str(self.object), self.object.pk
        model = self.object._meta.model_name
        response = super().form_valid(form)
        audit.record(
            action=f"store.{model}_deleted",
            entity_ref=(self.object._meta.label_lower, identifier),
            before={"id": identifier, "name": name},
            reason=reason[:300],
            request=self.request,
        )
        return response


# The audit mixins come second so that subclasses which skip the class below them with
# ``super(DashboardCreateView, self)`` are still recorded.
class DashboardCreateView(_AuditedSaveMixin, _FormStyleMixin, DashboardContextMixin, CreateView):
    template_name = "dashboard/crud/form.html"
    url_basename = ""
    singular_name = ""

    def get_success_url(self):
        return reverse(f"dashboard:{self.url_basename}-list")

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, f"'{self.object}' created successfully.")
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["form_mode"] = "create"
        context["singular_name"] = self.singular_name
        context["cancel_url"] = reverse(f"dashboard:{self.url_basename}-list")
        return context


class DashboardUpdateView(_AuditedSaveMixin, _FormStyleMixin, DashboardContextMixin, UpdateView):
    template_name = "dashboard/crud/form.html"
    url_basename = ""
    singular_name = ""

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.fields[REASON_FIELD] = reason_field()  # every edit says why
        return form

    def get_success_url(self):
        return reverse(f"dashboard:{self.url_basename}-list")

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, f"'{self.object}' updated successfully.")
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["form_mode"] = "edit"
        context["singular_name"] = self.singular_name
        context["cancel_url"] = reverse(f"dashboard:{self.url_basename}-list")
        return context


class DashboardDeleteView(_AuditedDeleteMixin, DashboardContextMixin, DeleteView):
    template_name = "dashboard/crud/confirm_delete.html"
    url_basename = ""
    singular_name = ""

    def get_success_url(self):
        return reverse(f"dashboard:{self.url_basename}-list")

    def post(self, request, *args, **kwargs):
        # Before anything else runs, including what a subclass does ahead of the delete.
        if not request.POST.get(REASON_FIELD, "").strip():
            messages.error(request, "Give a reason before deleting. It is saved in the audit trail.")
            return redirect(request.path)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        from django.db.models import ProtectedError
        try:
            obj_name = str(self.object)
            response = super().form_valid(form)
            messages.success(self.request, f"'{obj_name}' deleted.")
            return response
        except ProtectedError:
            obj_name = str(self.object)
            messages.error(
                self.request,
                f"Cannot delete this '{obj_name}' because it is included in an order."
            )
            return redirect(self.get_success_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["singular_name"] = self.singular_name
        context["cancel_url"] = reverse(f"dashboard:{self.url_basename}-list")
        return context
