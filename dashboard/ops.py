"""
Building blocks for the operations screens: one page template renders statistics, tables,
definition lists and action forms. Views stay declarative and every write goes through a service.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from core.exceptions import BusinessError


@dataclass
class Cell:
    text: object = ""
    url: str = ""
    tone: str = ""  # ok | wait | bad renders a status pill
    numeric: bool = False
    avatar: object = None  # a member whose picture is shown before the text
    avatar_size: str = "sm"
    small: bool = False  # secondary information: smaller picture, smaller muted text

    def __post_init__(self):
        self.text = display(self.text)


def display(value):
    """Human readable form of the value types that appear in tables."""
    if isinstance(value, datetime):
        return date_format(timezone.localtime(value), "j M Y, H:i")
    if isinstance(value, date):
        return date_format(value, "j M Y")
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return value


def member_cell(member, *, show: str = "id", avatar: bool = False, size: str = "sm", small: bool = False) -> Cell:
    """
    A member as a link to their record, so any table can lead to the person.

    ``show`` is ``"id"``, ``"name"`` or ``"both"``; ``avatar`` adds the picture, which is part of the link.
    """
    text = {"id": member.member_id, "name": member.full_name}.get(show, f"{member.full_name} ({member.member_id})")
    return Cell(text, url=reverse("dashboard:member-detail", args=[member.pk]), avatar=member if avatar else None, avatar_size=size, small=small)


def cell(value) -> Cell:
    if isinstance(value, Cell):
        return value
    return Cell("—" if value is None or value == "" else value)


def table(title: str, headers: list[str], rows, *, empty: str = "Nothing to show.", page=None, note: str = "", actions=()) -> dict:
    built = [[(header, cell(value)) for header, value in zip(headers, row)] for row in rows]
    return {"type": "table", "title": title, "headers": headers, "rows": built, "empty": empty, "page": page,
            "note": note, "actions": list(actions)}


def details(title: str, pairs, *, actions=()) -> dict:
    return {"type": "details", "title": title, "pairs": [(k, cell(v)) for k, v in pairs], "actions": list(actions)}


def summary(title: str, form: forms.Form, *, actions=()) -> dict:
    """
    The current values of a settings form as a definition list, for a page whose form opens in a pop-up,
    so the page shows what is set and the pop-up changes it.
    """
    pairs = []
    for name, item in form.fields.items():
        if item.widget.is_hidden:
            continue
        value = form.initial.get(name, item.initial)
        if isinstance(item, forms.BooleanField):
            value = "Yes" if value else "No"
        elif isinstance(item, forms.ChoiceField):
            value = dict(item.choices).get(value, value)
        pairs.append((item.label or name.replace("_", " ").capitalize(), value))
    return details(title, pairs, actions=actions)


@dataclass
class Action:
    """
    Something an administrator does. A page never shows a form in its body: an action with fields is a
    button that opens a pop-up, and one without fields (``button``) is a button that posts at once.
    ``form`` may be unbound; ``hidden`` fields identify what to do.
    """

    title: str
    url: str
    submit: str = "Save"
    form: forms.Form | None = None
    hidden: dict = field(default_factory=dict)
    confirm: str = ""
    style: str = "primary"
    help: str = ""
    include: str = ""  # a template shown after the fields
    slots_url: str = ""  # used by the position picker

    @property
    def multipart(self) -> bool:
        return bool(self.form) and self.form.is_multipart()

    @property
    def popup(self) -> bool:
        """A form that asks for something opens in a pop-up; a plain button is just a button."""
        return bool(self.form or self.include)


def button(label: str, url: str, *, hidden=None, confirm: str = "", style: str = "outline-secondary") -> Action:
    return Action(title="", url=url, submit=label, hidden=hidden or {}, confirm=confirm, style=style)


def style_form(form: forms.Form) -> forms.Form:
    for item in form.fields.values():
        widget = item.widget
        if isinstance(widget, forms.CheckboxInput):
            css = "form-check-input"
        elif isinstance(widget, (forms.Select, forms.SelectMultiple)):
            css = "form-select"
        else:
            css = "form-control"
        widget.attrs.setdefault("class", css)
    return form


class ActionForm(forms.Form):
    """Base class for operation forms: styled, with unique element ids per instance."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", f"id_{uuid.uuid4().hex[:6]}_%s")
        super().__init__(*args, **kwargs)
        style_form(self)


def run(request: HttpRequest, action, success: str, *, back: str) -> HttpResponse:
    """Execute a service call, report the outcome, and redirect (post/redirect/get)."""
    try:
        result = action()
    except BusinessError as exc:
        messages.error(request, exc.message)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, success.format(result=result))
    return redirect(back)


def cleaned(request: HttpRequest, form_class, *, back: str, **kwargs):
    """Validate a POSTed form. Returns (data, None) or (None, redirect with the errors)."""
    form = form_class(request.POST, request.FILES, **kwargs)
    if form.is_valid():
        return form.cleaned_data, None
    for name, errors in form.errors.items():
        label = form.fields[name].label or name.replace("_", " ") if name in form.fields else "Form"
        messages.error(request, f"{str(label).capitalize()}: {' '.join(errors)}")
    return None, redirect(back)


def paginate(request: HttpRequest, queryset, size: int = 25):
    return Paginator(queryset, size).get_page(request.GET.get("page"))


def page(request: HttpRequest, *, title: str, section: str, blocks: list, stats=(), filters=None, actions=(), subtitle: str = "", operations=()) -> HttpResponse:
    return render(
        request,
        "dashboard/ops/page.html",
        {
            "page_title": title,
            "subtitle": subtitle,
            "nav_section": section,
            "blocks": [b for b in blocks if b],
            "stats": stats,
            "filters": filters,
            "page_links": list(actions),
            "operations": [a for a in operations if a],
        },
    )


def link(label: str, name: str, *args, query: str = "") -> dict:
    return {"label": label, "url": reverse(name, args=args) + (f"?{query}" if query else "")}
