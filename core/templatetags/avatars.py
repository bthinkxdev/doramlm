"""A person's picture, or their initials on a colour when they have none."""

from django import template
from django.utils.html import format_html

from members.photos import photo_url

register = template.Library()

_SIZES = {"xs": "avatar--xs", "sm": "avatar--sm", "md": "avatar--md", "lg": "avatar--lg", "xl": "avatar--xl"}


def _initials(name: str) -> str:
    parts = [part for part in (name or "").split() if part]
    if not parts:
        return "?"
    return (parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")).upper()


@register.simple_tag
def avatar(member, size: str = "md"):
    """``{% avatar member "lg" %}``. Decorative: the name is always written beside it."""
    css = f"avatar {_SIZES.get(size, 'avatar--md')}"
    url = photo_url(member)
    if url:
        return format_html('<img class="{}" src="{}" alt="" width="96" height="96" loading="lazy">', css, url)
    shade = (getattr(member, "pk", 0) or 0) % 6
    return format_html(
        '<span class="{} avatar--tone-{}" aria-hidden="true">{}</span>', css, shade, _initials(getattr(member, "full_name", ""))
    )
