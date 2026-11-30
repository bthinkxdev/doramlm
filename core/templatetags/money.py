from django import template

from core.money import format_inr

register = template.Library()


@register.filter
def inr(paise) -> str:
    """``{{ amount_paise|inr }}``"""
    if paise is None or paise == "":
        return ""
    return format_inr(int(paise))


@register.filter
def percent_of_bps(bps) -> str:
    return f"{int(bps or 0) / 100:g}%"


@register.simple_tag(takes_context=True)
def page_query(context, page: int) -> str:
    """Current query string with the page number replaced."""
    query = context["request"].GET.copy()
    query["page"] = page
    return "?" + query.urlencode()
