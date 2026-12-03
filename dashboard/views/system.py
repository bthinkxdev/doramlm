"""Business overview, audit trail, background work, staff accounts, support and announcements."""

from __future__ import annotations

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accounts import security
from audit import services as audit
from audit.models import AuditLog
from compensation.models import RowProgress
from core.csv_export import csv_response
from core.exceptions import BusinessError
from core.money import format_inr
from dashboard.access import has_admin_perm, require_admin
from dashboard.metrics import platform_summary
from dashboard.ops import (
    Action,
    ActionForm,
    Cell,
    button,
    cleaned,
    details,
    forms_block,
    link,
    page,
    paginate,
    run,
    table,
)
from dashboard.permissions import PERMISSIONS, ROLE_PERMISSIONS
from events import services as events
from events.models import OutboxEvent
from members.models import Member
from notifications.models import Notification
from support import services as support
from support.models import SupportTicket

User = get_user_model()


class PeriodForm(ActionForm):
    start = forms.DateField(required=False, label="From", widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(required=False, label="To", widget=forms.DateInput(attrs={"type": "date"}))


def _summary_pairs(data: dict) -> list[tuple[str, object]]:
    labels = {
        "members_total": "Total members", "members_activated": "Activated members", "members_pending": "Awaiting activation",
        "members_new": "New registrations", "members_suspended": "Suspended members", "retail_customers": "Retail customers",
        "root_direct_referrals": "Root: direct referrals", "root_left_team": "Root: left team", "root_right_team": "Root: right team",
        "orders_paid": "Paid orders", "sales_revenue_paise": "Sales received", "refunds_count": "Refunds", "refunds_paise": "Refunded",
        "eligible_volume_paise": "Eligible business volume", "referral_commissions_paise": "Referral commissions (net)",
        "binary_commissions_paise": "Binary commissions (net)", "row_rewards_paise": "Cash row rewards (net)",
        "joining_bonuses_paise": "Joining bonuses (net)", "pair_income_paise": "Pair income (net)",
        "liability_pending_paise": "Pending earnings owed", "liability_available_paise": "Available wallet liability",
        "liability_reserved_paise": "Reserved for withdrawals", "recoverable_paise": "Recoverable from members",
        "token_liability_units": "Tokens outstanding", "withdrawals_open": "Open withdrawals", "withdrawals_open_paise": "Open withdrawal value",
        "withdrawals_paid": "Withdrawals paid", "withdrawals_paid_paise": "Cash paid to members", "payment_failures": "Failed payment attempts",
        "payments_needing_refund": "Payments needing refund", "events_dead": "Background failures", "events_waiting": "Background work waiting",
    }
    return [(labels[key], format_inr(value) if key.endswith("_paise") else value) for key, value in data.items()]


@require_admin("reports_view")
@require_GET
def business_overview(request):
    form = PeriodForm(request.GET or None)
    start = end = None
    if form.is_valid():
        start, end = form.cleaned_data["start"], form.cleaned_data["end"]
    data = platform_summary(start, end)
    if request.GET.get("export") == "csv":
        audit.record(action="report.business_exported", request=request)
        return csv_response("business-summary.csv", ["Measure", "Value"], [[k, str(v)] for k, v in _summary_pairs(data)])
    pairs = _summary_pairs(data)
    owed_from = list(data).index("liability_pending_paise")
    growth = (
        Member.objects.annotate(day=TruncDate("created_at")).values("day").annotate(total=Count("id")).order_by("-day")[:14]
    )
    rows = RowProgress.objects.filter(completed_at__isnull=False).values("row_number").annotate(total=Count("id")).order_by("row_number")
    query = request.GET.urlencode()
    alerts = []
    if data["payments_needing_refund"]:
        alerts.append(("Payments received that need a refund", Cell("Open reconciliation", url=reverse("dashboard:reconciliation"))))
    if data["events_dead"]:
        alerts.append(("Background work failed permanently", Cell("Review", url=reverse("dashboard:system-events"))))
    return page(
        request, title="Business overview", section="overview", filters=form,
        subtitle="Period filters apply to activity figures; liabilities and member totals are current.",
        stats=pairs[:owed_from],
        actions=[link("Export CSV", "dashboard:business", query=f"{query}&export=csv" if query else "export=csv")],
        blocks=[
            details("Alerts", alerts) if alerts else None,
            details("Money owed and paid", pairs[owed_from:]),
            table("Registrations by day", ["Date", "New members"], [[g["day"], g["total"]] for g in growth], empty="No registrations."),
            table("Completed rows", ["Row", "Members who completed it"], [[r["row_number"], r["total"]] for r in rows], empty="No completed rows."),
            table("Recent administrative activity", ["When", "Who", "Action"], [
                [a.created_at, a.actor_label or "system", a.action] for a in AuditLog.objects.all()[:12]
            ]) if has_admin_perm(request.user, "audit_view") else None,
        ],
    )


# --- audit trail ------------------------------------------------------------------------------------
class AuditFilter(ActionForm):
    action = forms.CharField(required=False, label="Action starts with")
    actor = forms.CharField(required=False, label="Username")
    record_type = forms.CharField(required=False, label="Record type, e.g. members.member")
    record_id = forms.CharField(required=False, label="Record ID")
    start = forms.DateField(required=False, label="From", widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(required=False, label="To", widget=forms.DateInput(attrs={"type": "date"}))


def _audit_queryset(request):
    form = AuditFilter(request.GET or None)
    queryset = AuditLog.objects.all()
    if form.is_valid():
        data = form.cleaned_data
        if data["action"]:
            queryset = queryset.filter(action__startswith=data["action"])
        if data["actor"]:
            queryset = queryset.filter(actor_label__iexact=data["actor"])
        if data["record_type"]:
            queryset = queryset.filter(entity_type__iexact=data["record_type"].strip())
        if data["record_id"]:
            queryset = queryset.filter(entity_id=data["record_id"].strip())
        if data["start"]:
            queryset = queryset.filter(created_at__date__gte=data["start"])
        if data["end"]:
            queryset = queryset.filter(created_at__date__lte=data["end"])
    return form, queryset


@require_admin("audit_view")
@require_GET
def audit_log(request):
    form, queryset = _audit_queryset(request)
    can_export = has_admin_perm(request.user, "audit_export")
    if request.GET.get("export") == "csv":
        if not can_export:
            audit.record(action="security.permission_denied", request=request, reason="audit_export: audit trail export")
            raise PermissionDenied("You do not have permission to export the audit trail.")
        audit.record(action="report.audit_exported", request=request, reason=request.GET.urlencode()[:200])
        rows = ([a.created_at.isoformat(), a.actor_label, a.action, a.entity_type, a.entity_id, a.before, a.after, a.reason, a.ip_address, a.request_id]
                for a in queryset.iterator(chunk_size=500))
        return csv_response("audit.csv", ["When", "Actor", "Action", "Entity", "ID", "Before", "After", "Reason", "IP", "Request"], rows)
    page_obj = paginate(request, queryset, 50)
    query = request.GET.urlencode()
    chain = audit.verify_chain(last=2000)
    return page(request, title="Audit trail", section="audit", filters=form,
                stats=[("Tamper check", f"Intact ({chain['checked']} latest entries verified)" if not chain["problems"]
                        else f"{len(chain['problems'])} PROBLEM(S): {chain['problems'][0]}")],
                actions=[link("Export CSV", "dashboard:audit-log", query=f"{query}&export=csv" if query else "export=csv")] if can_export else [],
                blocks=[table("", ["When", "Who", "Action", "Record", "Before", "After", "Reason", "IP"], [
                    [a.created_at, a.actor_label or "system", a.action, f"{a.entity_type} {a.entity_id}".strip(),
                     a.before, a.after, a.reason, a.ip_address] for a in page_obj.object_list
                ], page=page_obj, empty="No entries.")])


# --- background work ---------------------------------------------------------------------------------
@require_admin("system_manage")
@require_GET
def system_events(request):
    page_obj = paginate(request, OutboxEvent.objects.exclude(status="done").order_by("-id"))
    url = reverse("dashboard:system-events-action")
    failed = [button(f"Retry #{e.pk}", url, hidden={"event": e.pk}) for e in page_obj.object_list if e.status in ("dead", "failed")]
    return page(request, title="Background work", section="system", blocks=[
        table("Waiting or failed", ["No.", "Event", "Handler", "State", "Attempts", "Next try", "Error"], [
            [e.pk, e.event_type, e.handler.rsplit(".", 1)[-1], Cell(e.get_status_display(), tone="bad" if e.status == "dead" else "wait"),
             e.attempts, e.next_attempt_at, e.last_error[:200]] for e in page_obj.object_list
        ], page=page_obj, empty="All background work is complete."),
        forms_block("Actions", [button("Process due work now", url, hidden={"event": "all"}), *failed]),
    ])


@require_admin("system_manage")
@require_POST
def system_events_action(request):
    back = reverse("dashboard:system-events")
    target = request.POST.get("event", "")
    audit.record(action="system.events_retried", request=request, after={"event": target})
    if target == "all":
        return run(request, events.process_pending, "Processed {result} item(s).", back=back)
    event = get_object_or_404(OutboxEvent, pk=target if target.isdigit() else 0)
    return run(request, lambda: events.requeue(event), "Queued for another attempt.", back=back)


# --- staff and roles ---------------------------------------------------------------------------------
class StaffForm(ActionForm):
    username = forms.CharField(max_length=150)
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput, help_text="Temporary password, at least 10 characters.")
    roles = forms.MultipleChoiceField(choices=[(r, r) for r in ROLE_PERMISSIONS])


class RolesForm(ActionForm):
    roles = forms.MultipleChoiceField(choices=[(r, r) for r in ROLE_PERMISSIONS], required=False)
    reason = forms.CharField(max_length=300)


class ReasonForm(ActionForm):
    reason = forms.CharField(max_length=300)


@require_admin("staff_manage")
@require_GET
def staff_list(request):
    staff = [u for u in User.objects.filter(is_superuser=True) | User.objects.filter(groups__name__in=ROLE_PERMISSIONS) | User.objects.filter(is_staff=True)]
    staff = sorted({u.pk: u for u in staff}.values(), key=lambda u: u.username)
    rows = [
        [Cell(u.username, url=reverse("dashboard:staff-detail", args=[u.pk])), u.email, "Super Admin" if u.is_superuser else ", ".join(u.groups.values_list("name", flat=True)),
         Cell("Active" if u.is_active else "Disabled", tone="ok" if u.is_active else "bad"), u.last_login]
        for u in staff
    ]
    return page(request, title="Staff and roles", section="staff", blocks=[
        table("Administrators", ["Username", "Email", "Roles", "State", "Last sign-in"], rows),
        table("What each role may do", ["Role", "Permissions"], [
            [role, "\n".join(PERMISSIONS[p] for p in sorted(perms))] for role, perms in ROLE_PERMISSIONS.items()
        ]),
        forms_block("New staff account", [Action("Create account", reverse("dashboard:staff-create"), "Create", StaffForm(), collapsed=True)]),
    ])


def _require_authority(actor, roles) -> None:
    """Nobody can grant a permission they do not hold themselves."""
    from dashboard.access import admin_permissions

    wanted = set().union(*(ROLE_PERMISSIONS[r] for r in roles)) if roles else set()
    if not wanted <= admin_permissions(actor):
        raise BusinessError("You cannot grant permissions you do not have.")


@require_admin("staff_manage")
@require_POST
def staff_create(request):
    back = reverse("dashboard:staff-list")
    data, failure = cleaned(request, StaffForm, back=back)
    if failure:
        return failure

    @transaction.atomic
    def create():
        _require_authority(request.user, data["roles"])
        if User.objects.filter(username__iexact=data["username"]).exists() or User.objects.filter(email__iexact=data["email"]).exists():
            raise BusinessError("That username or email is already in use.")
        validate_password(data["password"], User(username=data["username"], email=data["email"]))
        user = User.objects.create_user(data["username"], data["email"], data["password"])
        user.groups.set([Group.objects.get_or_create(name=r)[0] for r in data["roles"]])
        audit.record(action="staff.created", entity=user, after={"roles": data["roles"]}, request=request)
        return user.username

    return run(request, create, "Created {result}.", back=back)


@require_admin("staff_manage")
@require_GET
def staff_detail(request, pk: int):
    user = get_object_or_404(User, pk=pk)
    url = reverse("dashboard:staff-action", args=[pk])
    roles = list(user.groups.values_list("name", flat=True))
    blocks = [
        details("Account", [("Username", user.username), ("Email", user.email), ("Super Admin", "Yes" if user.is_superuser else "No"),
                            ("Roles", ", ".join(roles)), ("State", "Active" if user.is_active else "Disabled"), ("Last sign-in", user.last_login)]),
        table("Recent sign-ins", ["When", "Result", "IP"], [
            [e.created_at, Cell("Signed in" if e.success else "Failed", tone="ok" if e.success else "bad"), e.ip_address]
            for e in user.login_events.all()[:20]
        ]),
    ]
    if user.pk != request.user.pk and (request.user.is_superuser or not user.is_superuser):
        blocks.append(forms_block("Actions", [
            Action("Change roles", url, "Save roles", RolesForm(initial={"roles": roles}), {"action": "roles"}, confirm="Change this person's access?"),
            Action("Disable or enable", url, "Disable" if user.is_active else "Enable", ReasonForm(), {"action": "toggle"}, confirm="Change whether this account can sign in?", style="danger"),
            button("Sign out all their sessions", url, hidden={"action": "sessions"}),
        ]))
    return page(request, title=f"Staff: {user.username}", section="staff", blocks=blocks, actions=[link("All staff", "dashboard:staff-list")])


@require_admin("staff_manage")
@require_POST
def staff_action(request, pk: int):
    user = get_object_or_404(User, pk=pk)
    back = reverse("dashboard:staff-detail", args=[pk])
    if user.pk == request.user.pk or (user.is_superuser and not request.user.is_superuser):
        audit.record(action="security.permission_denied", request=request, reason=f"staff action on {user.pk}")
        raise PermissionDenied("You cannot change this account.")
    action = request.POST.get("action")
    if action == "sessions":
        def revoke():
            count = security.revoke_sessions(user)
            audit.record(action="staff.sessions_revoked", entity=user, request=request)
            return count

        return run(request, revoke, "Signed out {result} session(s).", back=back)
    if action == "roles":
        data, failure = cleaned(request, RolesForm, back=back)
        if failure:
            return failure

        @transaction.atomic
        def save():
            before = list(user.groups.values_list("name", flat=True))
            _require_authority(request.user, data["roles"])
            user.groups.set([Group.objects.get_or_create(name=r)[0] for r in data["roles"]])
            security.revoke_sessions(user)
            audit.record(action="staff.roles_changed", entity=user, before={"roles": before}, after={"roles": data["roles"]}, reason=data["reason"], request=request)

        return run(request, save, "Roles updated.", back=back)
    data, failure = cleaned(request, ReasonForm, back=back)
    if failure:
        return failure
    if action == "toggle":
        @transaction.atomic
        def toggle():
            user.is_active = not user.is_active
            user.save(update_fields=["is_active"])
            if not user.is_active:
                security.revoke_sessions(user)
            audit.record(action="staff.enabled" if user.is_active else "staff.disabled", entity=user, reason=data["reason"], request=request)

        return run(request, toggle, "Account updated.", back=back)
    raise PermissionDenied


# --- support and announcements ------------------------------------------------------------------------
class TicketFilter(ActionForm):
    status = forms.ChoiceField(required=False, choices=[("", "All"), ("open", "Awaiting our reply"), ("answered", "Awaiting customer"), ("resolved", "Resolved")])
    category = forms.ChoiceField(required=False, choices=[("", "All"), ("order", "Order"), ("payment", "Payment"), ("wallet", "Wallet"), ("network", "Network"), ("grievance", "Grievance"), ("other", "Other")])


class ReplyForm(ActionForm):
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 5}), max_length=4000, label="Reply")
    resolve = forms.BooleanField(required=False, label="Mark as resolved")


class AnnouncementForm(ActionForm):
    audience = forms.ChoiceField(choices=[("all", "All members"), ("activated", "Activated members")])
    title = forms.CharField(max_length=200)
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 4}), max_length=2000, label="Message")


@require_admin("support_manage")
@require_GET
def ticket_list(request):
    form = TicketFilter(request.GET or None)
    queryset = SupportTicket.objects.select_related("user")
    if form.is_valid():
        for name in ("status", "category"):
            if form.cleaned_data[name]:
                queryset = queryset.filter(**{name: form.cleaned_data[name]})
    page_obj = paginate(request, queryset)
    return page(request, title="Support requests", section="support", filters=form, blocks=[
        table("", ["Request", "From", "Topic", "Subject", "State", "Updated"], [
            [Cell(t.number, url=reverse("dashboard:ticket-detail", args=[t.pk])), t.user.username, t.get_category_display(), t.subject,
             Cell(t.get_status_display(), tone="ok" if t.status == "resolved" else "wait"), t.updated_at]
            for t in page_obj.object_list
        ], page=page_obj, empty="No requests."),
        forms_block("Announcement", [Action("Send an announcement to members", reverse("dashboard:announce"), "Send", AnnouncementForm(),
                                            confirm="Send this announcement?", collapsed=True)]),
    ])


@require_admin("support_manage")
def ticket_detail(request, pk: int):
    ticket = get_object_or_404(SupportTicket.objects.select_related("user"), pk=pk)
    url = reverse("dashboard:ticket-detail", args=[pk])
    if request.method == "POST":
        data, failure = cleaned(request, ReplyForm, back=url)
        return failure or run(request, lambda: support.reply(ticket, author=request.user, body=data["body"], from_staff=True, resolve=data["resolve"]), "Reply sent.", back=url)
    return page(request, title=f"{ticket.number}: {ticket.subject}", section="support", actions=[link("All requests", "dashboard:ticket-list")], blocks=[
        details("Request", [("From", ticket.user.username), ("Email", ticket.user.email), ("Topic", ticket.get_category_display()), ("State", ticket.get_status_display())]),
        table("Conversation", ["When", "From", "Message"], [
            [m.created_at, "Staff" if m.from_staff else "Customer", m.body] for m in ticket.messages.all()
        ]),
        forms_block("Respond", [Action("Reply", url, "Send reply", ReplyForm())]),
    ])


@require_admin("support_manage")
@require_POST
def announce(request):
    back = reverse("dashboard:ticket-list")
    data, failure = cleaned(request, AnnouncementForm, back=back)
    if failure:
        return failure

    @transaction.atomic
    def send():
        members = Member.objects.filter(status="active")
        if data["audience"] == "activated":
            members = members.filter(activated_at__isnull=False)
        total = 0
        batch = []
        for user_id in members.values_list("user_id", flat=True).iterator(chunk_size=1000):
            batch.append(Notification(user_id=user_id, title=data["title"], body=data["body"]))
            if len(batch) == 1000:
                Notification.objects.bulk_create(batch)
                total, batch = total + len(batch), []
        Notification.objects.bulk_create(batch)
        total += len(batch)
        audit.record(action="notification.announcement_sent", request=request, after={"title": data["title"], "recipients": total})
        return total

    return run(request, send, "Sent to {result} member(s).", back=back)
