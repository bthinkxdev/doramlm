"""
The referral levels of one member: who is on each level and what each person has earned them.

Shared by the member's own page and the administrator's page, so both show the same figures. The
only differences are whose team it is and whether names are shown in full.
"""

from __future__ import annotations

from django.core.paginator import Paginator

from compensation.selectors import active_version, referral_earned_by_depth, referral_earned_by_member
from network import selectors as network

LEVEL_TABS = 5  # numbered tabs; "all" covers every level, however deep
ALL = "all"
DEEPEST = 60  # far beyond any real team, only to bound the level count query


def parse_level(raw: str) -> str | int:
    """``all`` or 1 to 5; anything else falls back to level 1."""
    raw = (raw or "").strip().lower()
    if raw == ALL:
        return ALL
    return int(raw) if raw.isdigit() and 1 <= int(raw) <= LEVEL_TABS else 1


def build(member, level, *, page_number=None, page_size: int = 20, full_names: bool = False, url=None, person_url=None) -> dict:
    """
    Everything the levels view needs for ``member``.

    ``url(key)`` makes the address of a tab (``key`` is ``"all"`` or a level number); ``person_url(member)``
    optionally makes the address of someone's own referrals page.
    """
    url = url or (lambda key: f"?level={key}")
    name = (lambda m: m.full_name) if full_names else (lambda m: network.display_name(m.full_name))
    node = member.sponsor_node
    counts = {row["level"]: row for row in network.sponsor_level_counts(member, levels=DEEPEST)}
    earned_by_depth = referral_earned_by_depth(member, node.path)
    version = active_version()
    rates = (
        {rule.level: rule.rate_bps for rule in version.referral_rules.all() if rule.category_id is None}
        if version
        else {}
    )

    def money(depths):
        return {
            "earned": sum(earned_by_depth.get(node.depth + d, {}).get("earned", 0) for d in depths),
            "held": sum(earned_by_depth.get(node.depth + d, {}).get("held", 0) for d in depths),
        }

    tabs = [
        {
            "key": ALL,
            "label": "All",
            "is_all": True,
            "level": None,
            "people": sum(row["total"] for row in counts.values()),
            "activated": sum(row["activated"] for row in counts.values()),
            "rate_bps": None,
            **money(counts.keys()),
        }
    ]
    for number in range(1, LEVEL_TABS + 1):
        tabs.append(
            {
                "key": number,
                "label": f"Level {number}",
                "is_all": False,
                "level": number,
                "people": counts.get(number, {}).get("total", 0),
                "activated": counts.get(number, {}).get("activated", 0),
                "rate_bps": rates.get(number),
                **money([number]),
            }
        )
    for tab in tabs:
        tab["current"] = tab["key"] == level
        tab["url"] = url(tab["key"])
    current = next(tab for tab in tabs if tab["current"])

    queryset = network.sponsor_team(member, level=None if level == ALL else level)
    page = Paginator(queryset, page_size).get_page(page_number)
    ids = [item.member_id for item in page.object_list]
    earned = referral_earned_by_member(member, ids)
    directs = network.direct_referral_counts(ids)
    people = [
        {
            "member": item.member,
            "member_id": item.member.member_id,
            "url": person_url(item.member) if person_url else "",
            "name": name(item.member),
            "level": item.depth - node.depth,
            "activated": item.member.activated_at is not None,
            "status": item.member.get_status_display(),
            "sponsor": name(item.sponsor) if item.depth - node.depth > 1 else "",
            "joined": item.created_at,
            "directs": directs.get(item.member_id, 0),
            "earned": earned.get(item.member_id, {}).get("earned", 0),
            "held": earned.get(item.member_id, {}).get("held", 0),
        }
        for item in page.object_list
    ]
    return {
        "tabs": tabs,
        "current": current,
        "plan": version,
        "people": people,
        "page_obj": page,
        "total_people": tabs[0]["people"],
        "total_earned": tabs[0]["earned"],
        "total_held": tabs[0]["held"],
    }
