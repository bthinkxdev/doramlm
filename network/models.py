"""
Two independent genealogies, each stored as a materialised path.

Sponsor tree  : who referred whom. Drives referral levels.
Placement tree: binary left/right positions. Drives rows and binary volume.

A node's path lists its ancestors, so ancestors, subtrees, legs and rows are single indexed
queries, and a cycle is impossible to represent.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Length


class Side(models.TextChoices):
    LEFT = "L", "Left"
    RIGHT = "R", "Right"


class Strategy:
    BALANCED = "balanced"  # shallowest free position, left to right
    OUTER = "outer"  # the far edge of the chosen leg
    CHOICES = (BALANCED, OUTER)


class SponsorNode(models.Model):
    member = models.OneToOneField("members.Member", on_delete=models.PROTECT, related_name="sponsor_node")
    sponsor = models.ForeignKey(
        "members.Member", null=True, blank=True, on_delete=models.PROTECT, related_name="direct_sponsored"
    )
    # "/1/8/31/": member primary keys from the root down to and including this member.
    path = models.TextField(unique=True)
    depth = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(sponsor__isnull=True, depth=0) | Q(sponsor__isnull=False, depth__gt=0),
                name="sponsor_root_shape",
            ),
            models.CheckConstraint(condition=~Q(sponsor=models.F("member")), name="sponsor_not_self"),
        ]

    def ancestor_ids(self) -> list[int]:
        """Sponsor upline, nearest first, excluding this member."""
        ids = [int(part) for part in self.path.strip("/").split("/")]
        return list(reversed(ids[:-1]))


class BinaryPosition(models.Model):
    member = models.OneToOneField("members.Member", on_delete=models.PROTECT, related_name="position")
    parent = models.ForeignKey(
        "members.Member", null=True, blank=True, on_delete=models.PROTECT, related_name="placement_children"
    )
    side = models.CharField(max_length=1, choices=Side.choices, blank=True)
    # "" for the root, then one L or R per level, e.g. "LRL".
    path = models.CharField(max_length=2000, blank=True, unique=True)
    depth = models.PositiveIntegerField()
    child_count = models.PositiveSmallIntegerField(default=0)
    placed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # The database, not the application, guarantees one occupant per parent and side.
            models.UniqueConstraint(fields=["parent", "side"], name="binary_parent_side_uniq"),
            models.CheckConstraint(
                condition=Q(parent__isnull=True, side="", depth=0, path="")
                | Q(parent__isnull=False, side__in=["L", "R"], depth__gt=0),
                name="binary_root_shape",
            ),
            models.CheckConstraint(condition=~Q(parent=models.F("member")), name="binary_not_own_parent"),
            models.CheckConstraint(condition=Q(child_count__lte=2), name="binary_max_two_children"),
            models.CheckConstraint(condition=Q(depth=Length("path")), name="binary_depth_matches_path"),
        ]
        indexes = [
            models.Index(fields=["depth", "path"], name="binary_depth_path_idx"),
            models.Index(
                fields=["depth", "path"], name="binary_open_slot_idx", condition=Q(child_count__lt=2)
            ),
        ]

    def __str__(self) -> str:
        return f"{self.member_id} @ {self.path or 'root'}"

    def ancestor_paths(self) -> list[str]:
        """Paths of every placement ancestor, nearest first."""
        return [self.path[:length] for length in range(self.depth - 1, -1, -1)]


class PlacementHistory(models.Model):
    """Append-only: every placement and administrative correction."""

    member = models.ForeignKey("members.Member", on_delete=models.PROTECT, related_name="placement_history")
    old_parent = models.ForeignKey("members.Member", null=True, on_delete=models.PROTECT, related_name="+")
    old_side = models.CharField(max_length=1, blank=True)
    new_parent = models.ForeignKey("members.Member", null=True, on_delete=models.PROTECT, related_name="+")
    new_side = models.CharField(max_length=1, blank=True)
    mode = models.CharField(max_length=20)
    reason = models.TextField(blank=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
