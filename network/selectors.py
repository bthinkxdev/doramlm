"""Bounded, indexed reads of both trees. Nothing here loads a whole network."""

from __future__ import annotations

from django.conf import settings
from django.db.models import Count, Max, Q

from members.photos import photo_url
from network.models import BinaryPosition, SponsorNode

MAX_TREE_DEPTH = 7  # at most 127 nodes per response
SLOT_LIMIT = 20  # vacant-position results per search


def public_node(position: BinaryPosition, *, full_name: bool = False) -> dict:
    """
    The only fields about another member that the network views may expose.

    Members see each other by first name and surname initial, with the picture the member chose.
    Administrators, who can open every member's record anyway, see the full name.
    """
    member = position.member
    return {
        "member_id": member.member_id,
        "name": member.full_name if full_name else display_name(member.full_name),
        "photo": photo_url(member),
        "status": member.status,
        "activated": member.activated_at is not None,
        "verified": member.kyc_status == "verified",
        "side": position.side,
        "placed_on": position.placed_at.date().isoformat(),
    }


def display_name(full_name: str) -> str:
    """First name plus surname initial."""
    parts = full_name.split()
    if not parts:
        return ""
    return parts[0] if len(parts) == 1 else f"{parts[0]} {parts[-1][0]}."


def team_counts(member) -> dict:
    position = BinaryPosition.objects.filter(member=member).first()
    empty = {"left": 0, "right": 0, "left_activated": 0, "right_activated": 0, "total": 0}
    if position is None:
        return empty
    left = Q(path__startswith=position.path + "L")
    right = Q(path__startswith=position.path + "R")
    activated = Q(member__activated_at__isnull=False)
    counts = BinaryPosition.objects.filter(left | right).aggregate(
        left=Count("id", filter=left),
        right=Count("id", filter=right),
        left_activated=Count("id", filter=left & activated),
        right_activated=Count("id", filter=right & activated),
    )
    counts["total"] = counts["left"] + counts["right"]
    return counts


def binary_tree(viewer_member, root_member, depth: int = 2) -> dict | None:
    """
    A bounded slice of the placement tree rooted at ``root_member``.

    Returns None when the requested root is not inside the viewer's own subtree.
    ``viewer_member=None`` means an administrator.
    """
    depth = max(1, min(int(depth), MAX_TREE_DEPTH))
    root = BinaryPosition.objects.select_related("member").filter(member=root_member).first()
    if root is None:
        return None
    viewer_path = ""
    if viewer_member is not None:
        viewer = BinaryPosition.objects.filter(member=viewer_member).first()
        if viewer is None or not root.path.startswith(viewer.path):
            return None
        viewer_path = viewer.path

    rows = list(
        BinaryPosition.objects.select_related("member")
        .filter(path__startswith=root.path, depth__lte=root.depth + depth)
        .order_by("depth", "path")
    )
    nodes = {}
    for position in rows:
        node = public_node(position, full_name=viewer_member is None)
        if viewer_member is None:
            node["id"] = position.member_id  # administrators only: lets the page link to the member's record
        node.update(
            row=position.depth - root.depth,
            has_children=position.child_count > 0,
            open_positions=2 - position.child_count,
            left=None,
            right=None,
        )
        nodes[position.path] = node
        if position.pk != root.pk:
            parent = nodes[position.path[:-1]]
            parent["left" if position.side == "L" else "right"] = node

    breadcrumb_paths = [root.path[:length] for length in range(len(viewer_path), len(root.path) + 1)]
    breadcrumb = [
        {"member_id": item.member.member_id, "name": item.member.full_name if viewer_member is None else display_name(item.member.full_name)}
        for item in BinaryPosition.objects.select_related("member").filter(path__in=breadcrumb_paths).order_by("depth")
    ]
    deepest = (
        BinaryPosition.objects.filter(path__startswith=root.path).aggregate(deepest=Max("depth"))["deepest"] or root.depth
    )
    return {
        "root": nodes[root.path],
        "depth": depth,
        "height": deepest - root.depth,  # how many levels the whole team below this member really has
        "breadcrumb": breadcrumb,
        "counts": team_counts(root_member),
    }


def placement_descendants(member, *, max_row: int | None = None, side: str = ""):
    """Flat, pageable queryset for the accessible table view."""
    position = BinaryPosition.objects.filter(member=member).first()
    if position is None:
        return BinaryPosition.objects.none()
    queryset = BinaryPosition.objects.select_related("member", "parent").filter(
        path__startswith=position.path + side, depth__gt=position.depth
    )
    if max_row:
        queryset = queryset.filter(depth__lte=position.depth + max_row)
    return queryset.order_by("depth", "path")


def sponsor_team(member, *, level: int | None = None):
    """Direct and indirect referrals, annotated through ``depth``."""
    node = SponsorNode.objects.filter(member=member).first()
    if node is None:
        return SponsorNode.objects.none()
    queryset = SponsorNode.objects.select_related("member", "sponsor").filter(
        path__startswith=node.path, depth__gt=node.depth
    )
    if level:
        queryset = queryset.filter(depth=node.depth + level)
    return queryset.order_by("depth", "member_id")


def sponsor_level_counts(member, levels: int = 10) -> list[dict]:
    node = SponsorNode.objects.filter(member=member).first()
    if node is None:
        return []
    rows = (
        SponsorNode.objects.filter(path__startswith=node.path, depth__gt=node.depth, depth__lte=node.depth + levels)
        .values("depth")
        .annotate(total=Count("id"), activated=Count("id", filter=Q(member__activated_at__isnull=False)))
        .order_by("depth")
    )
    return [{"level": r["depth"] - node.depth, "total": r["total"], "activated": r["activated"]} for r in rows]


def direct_referral_counts(member_ids) -> dict[int, int]:
    """member id -> how many people that member has referred directly."""
    rows = SponsorNode.objects.filter(sponsor_id__in=list(member_ids)).values("sponsor_id").annotate(total=Count("id"))
    return {row["sponsor_id"]: row["total"] for row in rows}


def open_slots(scope_member, *, query: str = "", full_name: bool = False, limit: int = SLOT_LIMIT) -> list[dict]:
    """
    Members of ``scope_member``'s binary team, the member included, that still have a free position.

    This is the only list a person adding someone may choose a placement from, so it never reaches
    outside the scope: not another leg of the tree, not the people above, not the platform.
    ``query`` narrows by member ID prefix or part of the name. Nearest to the scope member first, left to right.
    """
    root = BinaryPosition.objects.filter(member=scope_member).first()
    if root is None:
        return []
    queryset = BinaryPosition.objects.select_related("member").filter(
        path__startswith=root.path, child_count__lt=2, depth__lt=settings.BINARY_MAX_DEPTH
    )
    term = (query or "").strip()[:60]
    if term:
        queryset = queryset.filter(Q(member__member_id__istartswith=term) | Q(member__full_name__icontains=term))
    positions = list(queryset.order_by("depth", "path")[: max(1, min(limit, 50))])
    taken: dict[int, set] = {}
    for parent_id, side in BinaryPosition.objects.filter(parent_id__in=[p.member_id for p in positions]).values_list(
        "parent_id", "side"
    ):
        taken.setdefault(parent_id, set()).add(side)
    slots = []
    for position in positions:
        used = taken.get(position.member_id, set())
        slots.append(
            {
                "member_id": position.member.member_id,
                "name": position.member.full_name if full_name else display_name(position.member.full_name),
                "photo": photo_url(position.member),
                "is_scope": position.pk == root.pk,
                "leg": "" if position.pk == root.pk else position.path[len(root.path)],
                "row": position.depth - root.depth,
                "free": [side for side in ("L", "R") if side not in used],
            }
        )
    return slots
