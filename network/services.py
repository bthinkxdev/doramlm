"""All writes to the sponsor and binary trees."""

from __future__ import annotations

import re
from typing import Callable

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Value
from django.db.models.functions import Concat, Substr

from audit import services as audit
from core.exceptions import BusinessError
from events.services import publish
from network.models import BinaryPosition, PlacementHistory, Side, SponsorNode, Strategy

AUTO_PLACEMENT_RETRIES = 50

# Other apps register checks that can veto an administrative move (e.g. volume already booked).
_move_guards: list[Callable[[list[int]], str | None]] = []


def register_move_guard(guard: Callable[[list[int]], str | None]) -> None:
    _move_guards.append(guard)


class PlacementTaken(BusinessError):
    code = "position_taken"


class Preference:
    AUTO = "auto"
    LEFT = "left"
    RIGHT = "right"
    CHOICES = (AUTO, LEFT, RIGHT)


@transaction.atomic
def create_root(member, *, actor=None) -> BinaryPosition:
    SponsorNode.objects.create(member=member, sponsor=None, path=f"/{member.pk}/", depth=0)
    position = BinaryPosition.objects.create(member=member, parent=None, side="", path="", depth=0)
    PlacementHistory.objects.create(member=member, new_parent=None, mode="root", changed_by=actor)
    return position


@transaction.atomic
def create_sponsor_link(member, sponsor) -> SponsorNode:
    """Record who referred ``member``. Set once, at registration."""
    if member.pk == sponsor.pk:
        raise BusinessError("A member cannot sponsor themselves.", code="self_referral")
    parent = SponsorNode.objects.filter(member=sponsor).first()
    if parent is None:
        raise BusinessError("The sponsor is not part of the network.", code="invalid_sponsor")
    return SponsorNode.objects.create(
        member=member, sponsor=sponsor, path=f"{parent.path}{member.pk}/", depth=parent.depth + 1
    )


@transaction.atomic
def move_sponsor_branch(member, new_sponsor) -> dict:
    """
    Make ``new_sponsor`` the sponsor of ``member``, carrying everyone that member referred along.

    Only the sponsor tree changes; the binary placement is untouched. The caller records who did it
    and why. Returns what changed, for the audit entry.
    """
    node = SponsorNode.objects.select_for_update().get(member=member)  # no select_related: PostgreSQL refuses FOR UPDATE on a nullable join
    if node.sponsor_id is None:
        raise BusinessError("The first member has no sponsor.", code="root_immovable")
    if new_sponsor.pk == member.pk:
        raise BusinessError("A member cannot sponsor themselves.", code="self_referral")
    if node.sponsor_id == new_sponsor.pk:
        raise BusinessError("Nothing was changed.", code="no_change")
    target = SponsorNode.objects.select_for_update().filter(member=new_sponsor).first()
    if target is None:
        raise BusinessError("The sponsor is not part of the network.", code="invalid_sponsor")
    if target.path.startswith(node.path):
        raise BusinessError("A member cannot be referred by someone in their own team.", code="cycle")

    branch_ids = list(SponsorNode.objects.filter(path__startswith=node.path).select_for_update().values_list("member_id", flat=True))
    old_sponsor_id, old_path = node.sponsor_id, node.path
    new_path = f"{target.path}{member.pk}/"
    delta = target.depth + 1 - node.depth
    SponsorNode.objects.filter(pk=node.pk).update(sponsor=new_sponsor, path=new_path, depth=target.depth + 1)
    SponsorNode.objects.filter(member_id__in=branch_ids).exclude(pk=node.pk).update(
        path=Concat(Value(new_path), Substr("path", len(old_path) + 1)), depth=F("depth") + delta
    )
    return {"old_sponsor_id": old_sponsor_id, "old_path": old_path, "new_path": new_path, "moved": len(branch_ids)}


@transaction.atomic
def place_member(member, parent_member, side: str, *, mode: str = "manual", actor=None, reason: str = "") -> BinaryPosition:
    """
    Put ``member`` into one exact position.

    The parent row is locked, and ``binary_parent_side_uniq`` backs the check up, so two
    concurrent requests for the same slot cannot both succeed.
    """
    if side not in Side.values:
        raise BusinessError("Choose the left or the right position.", code="invalid_side")
    if member.pk == parent_member.pk:
        raise BusinessError("A member cannot be placed under themselves.", code="self_placement")
    parent = BinaryPosition.objects.select_for_update().filter(member=parent_member).first()
    if parent is None:
        raise BusinessError("The placement parent is not part of the binary network.", code="invalid_parent")
    if parent.depth + 1 > settings.BINARY_MAX_DEPTH:
        raise BusinessError("The maximum network depth has been reached.", code="max_depth")
    if BinaryPosition.objects.filter(member=member).exists():
        raise BusinessError("This member already has a binary position.", code="already_placed")
    if BinaryPosition.objects.filter(parent=parent_member, side=side).exists():
        raise PlacementTaken("That position is already occupied.")
    try:
        with transaction.atomic():
            position = BinaryPosition.objects.create(
                member=member,
                parent=parent_member,
                side=side,
                path=parent.path + side,
                depth=parent.depth + 1,
            )
    except IntegrityError as exc:
        raise PlacementTaken("That position is already occupied.") from exc
    BinaryPosition.objects.filter(pk=parent.pk).update(child_count=F("child_count") + 1)
    PlacementHistory.objects.create(
        member=member, new_parent=parent_member, new_side=side, mode=mode, reason=reason, changed_by=actor
    )
    publish("member.placed", {"member_id": member.pk}, dedupe_key=f"placed:{member.pk}:{position.path}")
    return position


def find_open_position(sponsor_member, preference: str, strategy: str) -> tuple[int, str]:
    """(parent member pk, side) of the next free slot under ``sponsor_member``."""
    if preference not in Preference.CHOICES or strategy not in Strategy.CHOICES:
        raise BusinessError("Unknown placement preference.", code="invalid_preference")
    sponsor = BinaryPosition.objects.filter(member=sponsor_member).first()
    if sponsor is None:
        raise BusinessError("The sponsor has no binary position.", code="invalid_sponsor")

    if strategy == Strategy.OUTER:
        side = Side.RIGHT if preference == Preference.RIGHT else Side.LEFT
        edge = (
            BinaryPosition.objects.filter(path__regex=f"^{re.escape(sponsor.path)}{side}+$")
            .order_by("-depth")
            .first()
        )
        return (edge or sponsor).member_id, side

    subtree_prefix = sponsor.path
    if preference != Preference.AUTO:
        side = Side.LEFT if preference == Preference.LEFT else Side.RIGHT
        subtree_prefix = sponsor.path + side
        if not BinaryPosition.objects.filter(path=subtree_prefix).exists():
            return sponsor.member_id, side
    open_node = (
        BinaryPosition.objects.filter(path__startswith=subtree_prefix, child_count__lt=2)
        .order_by("depth", "path")
        .first()
    )
    if open_node is None:
        raise BusinessError("No open position was found.", code="no_position")
    taken = set(
        BinaryPosition.objects.filter(parent_id=open_node.member_id).values_list("side", flat=True)
    )
    return open_node.member_id, Side.LEFT if Side.LEFT not in taken else Side.RIGHT


def resolve_slot(parent_member, side: str = "") -> str:
    """
    The side to use under ``parent_member``: the one asked for if it is free, or the only free one.

    Raises a clear error when nothing is free, when the side asked for is taken, and when both are
    free but none was chosen (a person must decide that, it changes the tree).
    """
    taken = set(BinaryPosition.objects.filter(parent=parent_member).values_list("side", flat=True))
    free = [value for value in (Side.LEFT, Side.RIGHT) if value not in taken]
    if not free:
        raise BusinessError("That member has no free position. Choose another member.", code="no_free_side")
    if side:
        if side not in Side.values:
            raise BusinessError("Choose the left or the right position.", code="invalid_side")
        if side in taken:
            raise PlacementTaken("That position is already taken. Choose the other side or another member.")
        return side
    if len(free) == 1:
        return free[0]
    raise BusinessError("Both positions are free. Choose left or right.", code="choose_side")


@transaction.atomic
def auto_place(member, sponsor_member, *, preference: str = Preference.AUTO, strategy: str = Strategy.BALANCED, actor=None) -> BinaryPosition:
    """Spillover placement. Retries when a concurrent registration takes the chosen slot."""
    from members.models import Member

    for _ in range(AUTO_PLACEMENT_RETRIES):
        parent_id, side = find_open_position(sponsor_member, preference, strategy)
        try:
            return place_member(
                member,
                Member.objects.get(pk=parent_id),
                side,
                mode=f"auto:{strategy}:{preference}",
                actor=actor,
            )
        except PlacementTaken:
            continue
    raise BusinessError("The network is busy. Please try again.", code="placement_busy")


def is_within_binary_subtree(root_member, other_member) -> bool:
    positions = dict(
        BinaryPosition.objects.filter(member_id__in=[root_member.pk, other_member.pk]).values_list("member_id", "path")
    )
    if len(positions) < (1 if root_member.pk == other_member.pk else 2):
        return False
    return positions[other_member.pk].startswith(positions[root_member.pk])


@transaction.atomic
def move_subtree(member, new_parent_member, side: str, *, actor, reason: str, request=None) -> BinaryPosition:
    """Administrative placement correction of a member together with everyone below them."""
    if not reason.strip():
        raise BusinessError("A reason is required to correct a placement.", code="reason_required")
    if side not in Side.values:
        raise BusinessError("Choose the left or the right position.", code="invalid_side")
    position = BinaryPosition.objects.select_for_update().get(member=member)
    if position.parent_id is None:
        raise BusinessError("The root member cannot be moved.", code="root_immovable")
    new_parent = BinaryPosition.objects.select_for_update().filter(member=new_parent_member).first()
    if new_parent is None:
        raise BusinessError("The new parent is not part of the binary network.", code="invalid_parent")
    if new_parent.path.startswith(position.path):
        raise BusinessError("A member cannot be moved into their own branch.", code="cycle")
    if BinaryPosition.objects.filter(parent=new_parent_member, side=side).exists():
        raise PlacementTaken("That position is already occupied.")

    subtree = BinaryPosition.objects.filter(path__startswith=position.path)
    member_ids = list(subtree.select_for_update().values_list("member_id", flat=True))
    for guard in _move_guards:
        objection = guard(member_ids)
        if objection:
            raise BusinessError(objection, code="move_blocked")

    old_parent_id, old_side, old_path = position.parent_id, position.side, position.path
    old_upline = position.ancestor_paths()
    new_path = new_parent.path + side
    delta = new_parent.depth + 1 - position.depth
    deepest = subtree.order_by("-depth").values_list("depth", flat=True).first()
    if deepest + delta > settings.BINARY_MAX_DEPTH:
        raise BusinessError("The move would exceed the maximum network depth.", code="max_depth")

    BinaryPosition.objects.filter(pk=position.pk).update(parent=new_parent_member, side=side, path=new_path, depth=new_parent.depth + 1)
    # Descendants first excluded: the moved node is already updated above.
    BinaryPosition.objects.filter(member_id__in=member_ids).exclude(pk=position.pk).update(
        path=Concat(Value(new_path), Substr("path", len(old_path) + 1)),
        depth=F("depth") + delta,
    )
    BinaryPosition.objects.filter(member_id=old_parent_id).update(child_count=F("child_count") - 1)
    BinaryPosition.objects.filter(pk=new_parent.pk).update(child_count=F("child_count") + 1)

    history = PlacementHistory.objects.create(
        member=member,
        old_parent_id=old_parent_id,
        old_side=old_side,
        new_parent=new_parent_member,
        new_side=side,
        mode="correction",
        reason=reason,
        changed_by=actor,
    )
    position.refresh_from_db()
    audit.record(
        action="network.placement_corrected",
        actor=actor,
        entity=member,
        before={"parent_id": old_parent_id, "side": old_side, "path": old_path},
        after={"parent_id": new_parent_member.pk, "side": side, "path": new_path, "moved": len(member_ids)},
        reason=reason,
        request=request,
    )
    # Both the old and the new upline gained or lost people on several rows at once.
    upline = BinaryPosition.objects.filter(path__in=[*old_upline, *position.ancestor_paths()])
    publish(
        "member.moved",
        {"member_ids": sorted(upline.values_list("member_id", flat=True))},
        dedupe_key=f"moved:{history.pk}",
    )
    return position
