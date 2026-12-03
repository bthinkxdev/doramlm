"""Members, genealogy, identity checks and placement corrections."""

from __future__ import annotations

import secrets

from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib import messages
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from audit import services as audit
from audit.models import AuditLog
from compensation.models import RowProgress
from compensation.selectors import commissions_for, joining_summary, pair_summary, purchase_summary, repurchase_summary
from compensation.services.rows import evaluate_member
from core.csv_export import csv_response
from core.money import format_inr, to_paise
from core.uploads import CONTENT_TYPES
from dashboard.access import has_admin_perm, require_admin
from dashboard.ops import (
    Action,
    ActionForm,
    Cell,
    button,
    cleaned,
    details,
    forms_block,
    link,
    member_cell,
    page,
    paginate,
    run,
    table,
)
from ledger import adjustments
from ledger.selectors import statement as cash_statement
from ledger.selectors import wallet_summary
from members import services as members
from members.models import KycSubmission, Member
from network import selectors as network_selectors
from network import services as network
from network.models import PlacementHistory
from payouts import services as payouts
from payouts.models import BankAccount
from portal import referrals as referral_levels
from tokens.selectors import summary as token_summary

_TONE = {"active": "ok", "verified": "ok", "approved": "ok", "applied": "ok", "pending": "wait", "requested": "wait"}


def status_cell(value: str, label: str) -> Cell:
    return Cell(label, tone=_TONE.get(value, "bad" if value in ("rejected", "suspended", "terminated") else "wait"))


class MemberFilter(ActionForm):
    q = forms.CharField(required=False, label="Member ID, name, email or mobile")
    status = forms.ChoiceField(
        required=False,
        choices=[("", "All"), ("activated", "Activated"), ("not_activated", "Not activated"), ("suspended", "Suspended"), ("terminated", "Terminated")],
    )


class RegisterForm(ActionForm):
    sponsor_code = forms.CharField(label="Referred by (member ID or referral code)", max_length=16)
    full_name = forms.CharField(max_length=150)
    email = forms.EmailField()
    mobile = forms.CharField(max_length=15)
    username = forms.CharField(max_length=150)
    password = forms.CharField(widget=forms.PasswordInput, help_text="Temporary password, at least 10 characters.")
    # Chosen in the position picker below (it fills these two); the server re-checks both.
    parent_code = forms.CharField(required=False, widget=forms.HiddenInput)
    side = forms.ChoiceField(required=False, choices=[("", "—"), ("L", "Left"), ("R", "Right")], widget=forms.HiddenInput)
    accept_agreement = forms.BooleanField(label="The applicant accepted the member agreement")


class ReasonForm(ActionForm):
    reason = forms.CharField(max_length=300)


class ProfileForm(ActionForm):
    full_name = forms.CharField(max_length=150)
    email = forms.EmailField()
    mobile = forms.CharField(max_length=15)
    username = forms.CharField(max_length=150)
    reason = forms.CharField(max_length=300, help_text="Required. Saved in the audit trail with what changed.")


class IdentifiersForm(ActionForm):
    member_id = forms.CharField(max_length=16, label="Member ID")
    referral_code = forms.CharField(max_length=16)
    reason = forms.CharField(max_length=300, help_text="Required. Saved in the audit trail with the old and new values.")


class SponsorForm(ActionForm):
    sponsor_code = forms.CharField(label="Referred by (member ID or referral code)", max_length=16)
    reason = forms.CharField(max_length=300, help_text="Required. Saved in the audit trail with the old and new sponsor.")


class PhotoForm(ActionForm):
    photo = forms.FileField(widget=forms.ClearableFileInput(attrs={"accept": "image/*"}))
    reason = forms.CharField(max_length=300)


class StatusForm(ReasonForm):
    status = forms.ChoiceField(choices=[("active", "Active"), ("suspended", "Suspended"), ("terminated", "Terminated (permanent)")])


class AdjustForm(ActionForm):
    wallet = forms.ChoiceField(choices=[("cash", "Cash (rupees)"), ("token", "Tokens")])
    direction = forms.ChoiceField(choices=[("credit", "Add"), ("debit", "Deduct")])
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0.01)
    reason = forms.CharField(max_length=300)
    key = forms.CharField(widget=forms.HiddenInput)

    def clean(self):
        data = super().clean()
        amount = data.get("amount")
        if amount is not None and data.get("wallet") == "token" and amount != amount.to_integral_value():
            self.add_error("amount", "Tokens are whole numbers.")
        return data


class MoveForm(ReasonForm):
    parent_code = forms.CharField(label="New parent (member ID)", max_length=16)
    side = forms.ChoiceField(choices=[("L", "Left"), ("R", "Right")])


def _filtered(request):
    form = MemberFilter(request.GET or None)
    queryset = Member.objects.select_related("sponsor_node__sponsor", "position")
    if form.is_valid():
        query = form.cleaned_data["q"].strip()
        if query:
            queryset = queryset.filter(
                Q(member_id__iexact=query) | Q(full_name__icontains=query) | Q(email__iexact=query) | Q(mobile=query)
            )
        status = form.cleaned_data["status"]
        if status in ("activated", "not_activated"):
            queryset = queryset.filter(activated_at__isnull=status == "not_activated")
        elif status:
            queryset = queryset.filter(status=status)
    return form, queryset


@require_admin("members_view")
@require_GET
def member_list(request):
    form, queryset = _filtered(request)
    page_obj = paginate(request, queryset)
    rows = [
        [
            Cell(m.member_id, url=reverse("dashboard:member-detail", args=[m.pk])),
            member_cell(m, show="name", avatar=True),
            member_cell(m.sponsor_node.sponsor, show="both", avatar=True, size="xs", small=True) if m.sponsor_node.sponsor else "Root",
            status_cell(m.status, m.get_status_display()),
            Cell("Activated" if m.activated_at else "Not activated", tone="ok" if m.activated_at else "wait"),
            m.get_kyc_status_display(),
            m.created_at,
        ]
        for m in page_obj.object_list
    ]
    can_manage = has_admin_perm(request.user, "members_manage")
    # Start from the signed-in person's own member record, else the root, so the position list loads at once.
    start = Member.objects.filter(user=request.user).first() or Member.objects.filter(is_root=True).first()
    register_form = RegisterForm(initial={"sponsor_code": start.referral_code if start else ""})
    return page(
        request,
        title="Members",
        section="members",
        filters=form,
        actions=[link("Export CSV", "dashboard:member-export", query=request.GET.urlencode()), link("Identity and bank checks", "dashboard:checks")],
        blocks=[
            table("", ["Member ID", "Name", "Referred by", "Status", "Activation", "Identity", "Joined"], rows,
                  page=page_obj, empty="No members match. Create the root member with the bootstrap_root_member command."),
        ],
        modal_actions=[
            Action(
                "Register a member", reverse("dashboard:member-register"), "Register", register_form,
                include="portal/_placement_picker.html", slots_url=reverse("dashboard:member-slots"),
            )
        ] if can_manage else (),
    )


@require_admin("members_view")
@require_GET
def member_export(request):
    _, queryset = _filtered(request)
    audit.record(action="report.members_exported", request=request)
    rows = (
        [m.member_id, m.full_name, m.email, m.mobile, m.status, "yes" if m.activated_at else "no", m.kyc_status,
         m.sponsor_node.sponsor.member_id if m.sponsor_node.sponsor else "", m.position.side, m.created_at.date().isoformat()]
        for m in queryset.iterator(chunk_size=500)
    )
    header = ["Member ID", "Name", "Email", "Mobile", "Status", "Activated", "KYC", "Referred by", "Side", "Joined"]
    return csv_response("members.csv", header, rows)


@require_admin("members_manage")
@require_GET
def member_slots(request):
    """Vacant positions in the typed sponsor's team, for the Register pop-up. Never the whole network."""
    sponsor = members.find_by_code(request.GET.get("sponsor", ""))
    if sponsor is None or sponsor.status != "active":
        return JsonResponse({"error": {"message": "Enter the referral code of an active member."}}, status=400)
    return JsonResponse(
        {
            "sponsor": {"member_id": sponsor.member_id, "name": sponsor.full_name, "is_me": False},
            "slots": network_selectors.open_slots(sponsor, query=request.GET.get("q", ""), full_name=True),
        }
    )


@require_admin("members_manage")
@require_POST
def member_register(request):
    back = reverse("dashboard:member-list")
    data, failure = cleaned(request, RegisterForm, back=back)
    if failure:
        return failure
    return run(
        request,
        lambda: members.register_member(
            members.Registration(**data),
            registered_by=Member.objects.filter(user=request.user).first(),  # empty for staff who are not members
            actor=request.user,
            request=request,
        ),
        "Registered {result}.",
        back=back,
    )


@require_admin("members_view", log_read="members.member")
@require_GET
def member_detail(request, pk: int):
    member = get_object_or_404(Member.objects.select_related("user", "sponsor_node__sponsor", "position__parent"), pk=pk)
    perms = lambda code: has_admin_perm(request.user, code)  # noqa: E731
    url = reverse("dashboard:member-action", args=[member.pk])
    team = network_selectors.team_counts(member)
    sponsor, position = member.sponsor_node.sponsor, member.position
    blocks = [
        details("Profile", [
            ("Photo", Cell("", avatar=member, avatar_size="xl")),
            ("Member ID", member.member_id), ("Name", member.full_name), ("Username", member.user.username),
            ("Email", member.email), ("Mobile", member.mobile), ("Referral code", member.referral_code),
            ("Status", status_cell(member.status, member.get_status_display())),
            ("Activated", member.activated_at), ("Email verified", member.email_verified_at),
            ("Identity", member.get_kyc_status_display()), ("Joined", member.created_at),
            ("Agreement", member.agreement_version),
        ]),
        details("Network", [
            ("Referred by", Cell(sponsor.member_id, url=reverse("dashboard:member-detail", args=[sponsor.pk])) if sponsor else "Root"),
            ("Placed under", Cell(position.parent.member_id, url=reverse("dashboard:member-detail", args=[position.parent.pk])) if position.parent else "Root"),
            ("Side", position.get_side_display()), ("Depth", position.depth),
            ("Direct referrals", member.direct_sponsored.count()),
            ("Left team", f"{team['left']} ({team['left_activated']} activated)"),
            ("Right team", f"{team['right']} ({team['right_activated']} activated)"),
        ]),
    ]
    if perms("wallets_view"):
        cash, tokens = wallet_summary(member), token_summary(member)
        blocks.append(details("Wallets", [
            ("Cash available", format_inr(cash["available"])), ("Pending", format_inr(cash["pending"])),
            ("Reserved", format_inr(cash["reserved"])), ("Recoverable", format_inr(cash["recoverable"])),
            ("Total earned", format_inr(cash["total_earned"])), ("Withdrawn", format_inr(cash["total_withdrawn"])),
            ("Tokens available", tokens["available"]), ("Tokens reserved", tokens["reserved"]),
        ]))
        purchases, pair, joined, repurchase = purchase_summary(member), pair_summary(member), joining_summary(member), repurchase_summary(member)
        blocks.append(details("Purchases and income", [
            ("Orders paid", purchases["count"]), ("Total purchases", f"₹{purchases['spent']:.2f}"),
            ("Activated by order", purchases["activation_order"].order_number if purchases["activation_order"] else "Not by a purchase"),
            ("Joining bonuses", f"{format_inr(joined['earned_paise'])} from {joined['count']} member(s)"),
            ("Pairs", f"{pair['pairs']} formed ({pair['left']} left, {pair['right']} right activated)"),
            ("Pair income paid", f"{format_inr(pair['paid_paise'])} for {pair['paid_pairs']} pair(s)"),
            ("Pairs waiting for Monday", f"{format_inr(pair['waiting_paise'])} for {pair['waiting_pairs']} pair(s)"),
            ("Repurchase referral earned", f"{format_inr(repurchase['earned_paise'])}, {format_inr(repurchase['held_paise'])} still held"),
        ]))
        blocks.append(table("Pair rows", ["Row", "Left", "Right", "Pairs"], [
            [r["row"], r["left"], r["right"], r["pairs"]] for r in pair["rows"]
        ], empty="Nobody below this member is activated yet."))
        blocks.append(table("Referral levels and repurchase commission", ["Level", "Rate", "Members", "Activated", "Commission", "Still held"], [
            [t["label"], f"{t['rate_bps'] / 100:g}%" if t["rate_bps"] else "—", t["people"], t["activated"], format_inr(t["earned"]), format_inr(t["held"])]
            for t in referral_levels.build(member, 1, page_size=1, full_names=True)["tabs"]
        ]))
        blocks.append(table("Purchase history", ["Order", "Paid", "Status", "Total"], [
            [o.order_number, o.paid_at, o.get_order_status_display(), f"₹{o.total_amount:.2f}"] for o in purchases["history"]
        ], empty="No purchases yet."))
        blocks.append(table("Wallet transactions", ["Date", "Description", "Amount", "Balance after"], [
            [line.entry.created_at, line.entry.description, ("+" if line.direction == "C" else "−") + format_inr(line.amount_paise), format_inr(line.balance_after_paise)]
            for line in cash_statement(member)[:10]
        ], empty="No cash transactions yet."))
        blocks.append(table("Recent earnings", ["Date", "Type", "Amount", "Reversed", "Status"], [
            [c.created_at, c.get_kind_display(), format_inr(c.amount_paise), format_inr(c.reversed_paise), c.get_status_display()]
            for c in commissions_for(member)[:10]
        ]))
    blocks.append(table("Row progress", ["Plan", "Row", "Qualified", "Required", "Completed"], [
        [str(r.version), r.row_number, r.qualified, r.required, r.completed_at]
        for r in RowProgress.objects.filter(member=member).select_related("version__plan")[:40]
    ], actions=[button("Recalculate rows", url, hidden={"action": "evaluate"})] if perms("members_manage") else []))
    blocks.append(table("Status history", ["When", "Field", "From", "To", "Reason", "By"], [
        [h.created_at, h.field, h.from_value, h.to_value, h.reason, h.changed_by] for h in member.status_history.select_related("changed_by")[:20]
    ]))
    blocks.append(table("Placement history", ["When", "Parent", "Side", "Mode", "Reason", "By"], [
        [h.created_at, h.new_parent.member_id if h.new_parent else "Root", h.new_side, h.mode, h.reason, h.changed_by]
        for h in member.placement_history.select_related("new_parent", "changed_by")
    ]))

    if perms("audit_view"):
        trail = AuditLog.objects.filter(entity_type="members.member", entity_id=str(member.pk))[:40]
        blocks.append(table("Change and access history", ["When", "Who", "What", "Before", "After", "Reason", "From"], [
            [a.created_at, a.actor_label or "system", a.action, a.before, a.after, a.reason, a.ip_address] for a in trail
        ], empty="Nothing has been changed or opened yet.",
            note="Every edit and every time this record was opened, newest first. Entries cannot be changed or removed."))

    actions = []
    if perms("members_manage"):
        if not member.activated_at:
            actions.append(Action("Activate membership", url, "Activate", ReasonForm(), {"action": "activate"}))
        actions.append(Action("Change account status", url, "Change status", StatusForm(initial={"status": member.status}), {"action": "status"},
                              confirm="Change this member's account status?"))
    if perms("members_edit"):
        actions.append(Action(
            "Edit profile", url, "Save changes",
            ProfileForm(initial={"full_name": member.full_name, "email": member.email, "mobile": member.mobile, "username": member.user.username}),
            {"action": "profile"}, confirm="Save these changes to the member's details?",
            help="Name, contact details and sign-in name. Money records cannot be changed here.",
        ))
        if settings.COMPENSATION_UNLOCKED_FOR_TESTING:
            actions.append(Action(
                "Change member ID and referral code", url, "Save IDs",
                IdentifiersForm(initial={"member_id": member.member_id, "referral_code": member.referral_code}),
                {"action": "identifiers"}, style="danger", confirm="Change this member's ID or referral code?",
                help="Development site only. Links and codes already shared stop working. Old and new values are kept in the status history and the audit log.",
            ))
        actions.append(Action("Change photo", url, "Upload photo", PhotoForm(), {"action": "photo"}))
        if member.photo:
            actions.append(Action("Remove photo", url, "Remove photo", ReasonForm(), {"action": "photo_remove"}, style="danger",
                                  confirm="Remove this member's photo?"))
    if perms("wallets_adjust"):
        actions.append(Action("Adjust a wallet", url, "Request adjustment", AdjustForm(initial={"key": secrets.token_hex(16)}), {"action": "adjust"},
                              confirm="Post this wallet adjustment?", help="Adjustments are permanent ledger entries and are audited."))
    if perms("network_manage") and sponsor and settings.COMPENSATION_UNLOCKED_FOR_TESTING:
        actions.append(Action(
            "Change who referred this member", url, "Change sponsor", SponsorForm(initial={"sponsor_code": sponsor.member_id}),
            {"action": "sponsor"}, style="danger", confirm="Move this member and everyone they referred under a new sponsor?",
            help="Development site only. Their referral team moves with them; the binary placement does not. Income already paid is never taken back.",
        ))
    if perms("network_manage") and position.parent:
        actions.append(Action("Correct binary placement", url, "Move branch", MoveForm(), {"action": "move"}, style="danger",
                              confirm="Move this member and everyone below them?", help="Not possible once business volume has been booked from this branch, or once pairs above it have been paid."))
    if actions:
        blocks.append(forms_block("Actions", actions))
    return page(request, title=f"{member.member_id} · {member.full_name}", section="members", blocks=blocks,
                actions=[link("All members", "dashboard:member-list"), link("Binary tree", "dashboard:network-tree", query=f"member={member.member_id}")]
                + ([link("Edit member", "dashboard:member-detail", member.pk, fragment="actions")] if perms("members_edit") else []))


_ACTION_PERMISSION = {"activate": "members_manage", "status": "members_manage", "evaluate": "members_manage", "adjust": "wallets_adjust", "move": "network_manage",
                      "profile": "members_edit", "photo": "members_edit", "photo_remove": "members_edit",
                      "identifiers": "members_edit", "sponsor": "network_manage"}
_ACTION_FORM = {"activate": ReasonForm, "status": StatusForm, "adjust": AdjustForm, "move": MoveForm,
                "profile": ProfileForm, "photo": PhotoForm, "photo_remove": ReasonForm,
                "identifiers": IdentifiersForm, "sponsor": SponsorForm}


@require_admin("members_view")
@require_POST
def member_action(request, pk: int):
    member = get_object_or_404(Member, pk=pk)
    back = reverse("dashboard:member-detail", args=[pk])
    action = request.POST.get("action", "")
    permission = _ACTION_PERMISSION.get(action)
    if permission is None:
        raise Http404("Unknown action.")
    if not has_admin_perm(request.user, permission):
        from django.core.exceptions import PermissionDenied

        audit.record(action="security.permission_denied", request=request, reason=f"{permission}: member {action}")
        raise PermissionDenied
    if action == "evaluate":
        return run(request, lambda: len(evaluate_member(member)), "Recalculated {result} row(s).", back=back)
    data, failure = cleaned(request, _ACTION_FORM[action], back=back)
    if failure:
        return failure
    if action == "profile":
        return run(request, lambda: members.update_profile(member, full_name=data["full_name"], email=data["email"], mobile=data["mobile"], username=data["username"],
                                                           reason=data["reason"], actor=request.user, request=request), "Profile updated.", back=back)
    if action == "identifiers":
        return run(request, lambda: members.change_identifiers(member, member_id=data["member_id"], referral_code=data["referral_code"],
                                                               reason=data["reason"], actor=request.user, request=request), "Member ID and referral code updated.", back=back)
    if action == "sponsor":
        new_sponsor = members.find_by_code(data["sponsor_code"])
        if new_sponsor is None:
            messages.error(request, "No member has that ID or referral code.")
            return redirect(back)
        return run(request, lambda: members.change_sponsor(member, new_sponsor, reason=data["reason"], actor=request.user, request=request), "Sponsor changed.", back=back)
    if action == "photo":
        return run(request, lambda: members.change_photo(member, data["photo"], reason=data["reason"], actor=request.user, request=request), "Photo changed.", back=back)
    if action == "photo_remove":
        return run(request, lambda: members.change_photo(member, None, reason=data["reason"], actor=request.user, request=request), "Photo removed.", back=back)
    if action == "activate":
        return run(request, lambda: members.activate(member, reason=data["reason"], actor=request.user, request=request), "Member activated.", back=back)
    if action == "status":
        return run(request, lambda: members.set_status(member, data["status"], reason=data["reason"], actor=request.user, request=request), "Status updated.", back=back)
    if action == "adjust":
        amount = to_paise(data["amount"]) if data["wallet"] == "cash" else int(data["amount"])
        if data["direction"] == "debit":
            amount = -amount
        return run(
            request,
            lambda: adjustments.request_adjustment(member, wallet=data["wallet"], amount=amount, reason=data["reason"], key=data["key"], actor=request.user, request=request).get_status_display(),
            "Adjustment: {result}.",
            back=back,
        )
    parent = members.find_by_code(data["parent_code"])
    if parent is None:
        messages.error(request, "No member has that ID.")
        return redirect(back)
    return run(request, lambda: network.move_subtree(member, parent, data["side"], actor=request.user, reason=data["reason"], request=request), "Placement corrected.", back=back)


@require_admin("members_view")
@require_GET
def network_tree(request):
    return page(request, title="Binary network", section="network",
                actions=[link("Placement history", "dashboard:placement-history")],
                blocks=[{"type": "tree", "title": "", "url": reverse("api:admin-binary-tree"), "member": request.GET.get("member", "")[:16],
                             "detail_url": reverse("dashboard:member-detail", args=[0])}])


@require_admin("members_view")
@require_GET
def member_referrals(request):
    """
    Referral levels of any member, starting from the first member (the top of the network).

    Names are shown in full and every person links to their own referrals, so an administrator can
    walk down the whole network. Amounts are what each person has earned the member being viewed.
    """
    top = Member.objects.filter(is_root=True).first()
    asked = request.GET.get("member", "").strip()
    subject = members.find_by_code(asked) if asked else top
    if asked and subject is None:
        messages.error(request, "No member has that ID or code. Showing the first member instead.")
        subject = top
    if subject is None:
        return page(request, title="Referrals", section="referrals",
                    blocks=[table("", ["Member"], [], empty="No members yet. Create the root member with the bootstrap_root_member command.")])

    def tab_url(key):
        return "?" + urlencode({"member": subject.member_id, "level": key})

    def person_url(person):
        return "?" + urlencode({"member": person.member_id})

    ref = referral_levels.build(
        subject, referral_levels.parse_level(request.GET.get("level", "")), page_number=request.GET.get("page"),
        page_size=25, full_names=True, url=tab_url, person_url=person_url,
    )
    sponsor = subject.sponsor_node.sponsor
    head = {
        "type": "referral_head",
        "title": "",
        "subject": subject,
        "position": "First member, the top of the network" if subject.is_root else (
            f"Referred by {sponsor.full_name} ({sponsor.member_id})" if sponsor else "Not referred by anyone"),
        "position_url": "" if subject.is_root or not sponsor else person_url(sponsor),
        "record_url": reverse("dashboard:member-detail", args=[subject.pk]),
        "status": subject.get_status_display(),
        "tone": "ok" if subject.status == "active" else "bad",
        "people": ref["total_people"],
        "earned": format_inr(ref["total_earned"]),
        "held": format_inr(ref["total_held"]),
    }
    links = [link("Binary tree", "dashboard:network-tree", query=urlencode({"member": subject.member_id}))]
    if not subject.is_root and top is not None:
        links.insert(0, {"label": "Back to the first member", "url": reverse("dashboard:member-referrals")})
    return page(
        request, title="Referrals", section="referrals",
        actions=links, blocks=[head, {"type": "referrals", "title": "", "ref": ref}],
    )


@require_admin("members_view")
@require_GET
def placement_history(request):
    page_obj = paginate(request, PlacementHistory.objects.select_related("member", "new_parent", "old_parent", "changed_by"))
    return page(request, title="Placement history", section="network", blocks=[
        table("", ["When", "Member", "From", "To", "Mode", "Reason", "By"], [
            [h.created_at, member_cell(h.member),
             Cell(f"{h.old_parent.member_id} {h.old_side}", url=reverse("dashboard:member-detail", args=[h.old_parent.pk])) if h.old_parent else "—",
             Cell(f"{h.new_parent.member_id} {h.new_side}", url=reverse("dashboard:member-detail", args=[h.new_parent.pk])) if h.new_parent else "Root",
             h.mode, h.reason, h.changed_by]
            for h in page_obj.object_list
        ], page=page_obj)
    ])


# --- identity and bank verification ---------------------------------------------------------------
class DecisionForm(ActionForm):
    decision = forms.ChoiceField(choices=[("approve", "Approve"), ("reject", "Reject")])
    reason = forms.CharField(required=False, max_length=300, label="Reason (required to reject)")


@require_admin("kyc_review")
@require_GET
def checks(request):
    from core.crypto import decrypt, mask

    blocks = []
    pending = KycSubmission.objects.filter(status="pending").select_related("member").order_by("id")[:25]
    for item in pending:
        blocks.append(details(f"Identity: {item.member.member_id} · {item.member.full_name}", [
            ("Document", item.get_document_type_display()), ("Number", mask(decrypt(item.number_encrypted))),
            ("Submitted", item.created_at),
            ("File", Cell("Open document", url=reverse("dashboard:kyc-document", args=[item.pk]))),
        ]))
        blocks.append(forms_block("", [Action("Decision", reverse("dashboard:kyc-review", args=[item.pk]), "Record decision", DecisionForm())]))
    accounts = BankAccount.objects.filter(status="pending").select_related("member").order_by("id")[:25]
    for account in accounts:
        blocks.append(details(f"Bank account: {account.member.member_id} · {account.member.full_name}", [
            ("Holder", account.holder_name), ("Bank", account.bank_name), ("IFSC", account.ifsc),
            ("Account number", decrypt(account.account_encrypted)),
        ]))
        blocks.append(forms_block("", [Action("Decision", reverse("dashboard:bank-review", args=[account.pk]), "Record decision", DecisionForm())]))
    if accounts:
        audit.record(action="bank_account.viewed_for_review", request=request, after={"ids": [a.pk for a in accounts]})
    if not blocks:
        blocks = [table("", ["Queue"], [], empty="Nothing is waiting for review.")]
    return page(request, title="Identity and bank checks", section="checks", blocks=blocks)


@require_admin("kyc_review")
@require_GET
def kyc_document(request, pk: int):
    submission = get_object_or_404(KycSubmission, pk=pk)
    audit.record(action="kyc.document_viewed", entity=submission, request=request)
    extension = submission.document.name.rsplit(".", 1)[-1]
    response = FileResponse(submission.document.open("rb"), content_type=CONTENT_TYPES.get(extension, "application/octet-stream"))
    response["Content-Disposition"] = f'attachment; filename="kyc-{submission.pk}.{extension}"'
    return response


def _decide(request, obj, service):
    back = reverse("dashboard:checks")
    data, failure = cleaned(request, DecisionForm, back=back)
    if failure:
        return failure
    return run(request, lambda: service(obj, approve=data["decision"] == "approve", actor=request.user, reason=data["reason"], request=request), "Decision recorded.", back=back)


@require_admin("kyc_review")
@require_POST
def kyc_review(request, pk: int):
    return _decide(request, get_object_or_404(KycSubmission, pk=pk), members.review_kyc)


@require_admin("kyc_review")
@require_POST
def bank_review(request, pk: int):
    return _decide(request, get_object_or_404(BankAccount, pk=pk), payouts.review_bank_account)
