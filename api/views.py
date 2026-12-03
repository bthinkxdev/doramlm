"""Version 1 of the platform API. Views validate input, call a service and shape the output."""

from __future__ import annotations

from django.contrib.auth import login, logout
from django.db.models import Q
from django.urls import reverse
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from accounts.auth_views import password_login
from accounts.security import is_staff_user
from api import serializers as s
from api.pagination import BoundedPagination
from api.permissions import IsMember, admin_permission
from audit.models import AuditLog
from catalog.models import Product
from compensation.models import CommissionKind, RowEntitlement, RowProgress
from compensation.selectors import active_version, commissions_for
from core.exceptions import BusinessError
from core.params import to_int
from ledger import selectors as cash
from members import photos
from members import services as members
from members.models import Member
from network import selectors as network
from network import services as network_services
from network.models import BinaryPosition
from notifications.models import Notification
from orders.models import Order
from api.throttling import SensitiveThrottle
from payouts import services as payouts
from payouts.models import PayoutRequest
from support import services as support
from support.models import SupportTicket
from tokens import selectors as token_selectors


def paginated(request, queryset, shape):
    paginator = BoundedPagination()
    page = paginator.paginate_queryset(queryset, request)
    return paginator.get_paginated_response([shape(item) for item in page])


def valid(serializer_class, request) -> dict:
    serializer = serializer_class(data=request.data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def int_param(request, name: str, default: int, lowest: int, highest: int) -> int:
    try:
        return max(lowest, min(int(request.query_params.get(name, default)), highest))
    except (TypeError, ValueError):
        return default


def not_found(what: str = "Item"):
    return BusinessError(f"{what} not found.", code="not_found")


# --- authentication ------------------------------------------------------------------------------
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([SensitiveThrottle])
def auth_login(request):
    data = valid(s.LoginInput, request)
    user, error = password_login(request._request, data["identifier"], data["password"])
    if user is None:
        return Response({"error": {"code": "auth_failed", "message": error}}, status=401)
    login(request._request, user, backend="django.contrib.auth.backends.ModelBackend")
    return Response({"user_id": user.pk})


@api_view(["POST"])
def auth_logout(request):
    logout(request._request)
    return Response(status=204)


@api_view(["GET"])
def auth_me(request):
    member = Member.objects.filter(user=request.user).first()
    return Response(
        {
            "username": request.user.get_username(),
            "is_staff": is_staff_user(request.user),
            "member": s.member_profile(member) if member else None,
        }
    )


# --- membership ------------------------------------------------------------------------------------
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([SensitiveThrottle])
def member_register(request):
    """Public registration, or an upgrade of the signed-in shopping account."""
    # Session authentication enforces CSRF only for signed-in users; require it for visitors too.
    from rest_framework.authentication import SessionAuthentication

    SessionAuthentication().enforce_csrf(request)
    data = valid(s.RegistrationInput, request)
    user = request.user if request.user.is_authenticated else None
    if user is not None:
        data = {**data, "email": user.email, "username": "", "password": ""}
    member = members.register_member(
        members.Registration(**data), existing_user=user, actor=user, request=request._request
    )
    if user is None:
        login(request._request, member.user, backend="django.contrib.auth.backends.ModelBackend")
    return Response({"member_id": member.member_id, "redirect": reverse("portal:home")}, status=201)


@api_view(["POST"])
@permission_classes([IsMember])
@throttle_classes([SensitiveThrottle])
def member_add(request):
    """A member adds someone to their own team. The sponsor defaults to the member."""
    data = valid(s.AddMemberInput, request)
    data["sponsor_code"] = data["sponsor_code"].strip() or request.member.referral_code
    added = members.register_member(
        members.Registration(**data), registered_by=request.member, actor=request.user, request=request._request
    )
    return Response({"member_id": added.member_id, "message": f"{added.full_name} was added as {added.member_id}."}, status=201)


@api_view(["GET"])
@permission_classes([IsMember])
def placement_slots(request):
    """Vacant positions the signed-in member may choose from: their sponsor's team, inside their own."""
    member = request.member
    code = request.query_params.get("sponsor", "").strip()
    sponsor = members.find_by_code(code) if code else member
    if (
        sponsor is None
        or sponsor.status != "active"
        or not network_services.is_within_binary_subtree(member, sponsor)
    ):
        raise BusinessError("Enter the referral code of yourself or someone in your team.", code="invalid_sponsor")
    return Response(
        {
            "sponsor": {
                "member_id": sponsor.member_id,
                "name": network.display_name(sponsor.full_name),
                "is_me": sponsor.pk == member.pk,
            },
            "slots": network.open_slots(sponsor, query=request.query_params.get("q", "")),
        }
    )


@api_view(["GET"])
@permission_classes([IsMember])
def member_me(request):
    member = request.member
    sponsor = member.sponsor_node.sponsor
    return Response(
        {
            **s.member_profile(member),
            "sponsor": {"member_id": sponsor.member_id, "name": network.display_name(sponsor.full_name)}
            if sponsor
            else None,
            "team": network.team_counts(member),
        }
    )


@api_view(["POST"])
@permission_classes([IsMember])
@throttle_classes([SensitiveThrottle])
def member_kyc(request):
    data = valid(s.KycInput, request)
    members.submit_kyc(request.member, request=request._request, **data)
    return Response({"status": "pending", "message": "Documents received for review."}, status=201)


@api_view(["POST"])
@permission_classes([IsMember])
@throttle_classes([SensitiveThrottle])
def member_photo(request):
    data = valid(s.PhotoInput, request)
    photos.set_photo(request.member, data["photo"])
    return Response({"photo": photos.photo_url(request.member), "message": "Your photo was saved."}, status=201)


@api_view(["POST"])
@permission_classes([IsMember])
def member_photo_remove(request):
    photos.remove_photo(request.member)
    return Response({"message": "Your photo was removed."})


@api_view(["POST"])
@permission_classes([IsMember])
@throttle_classes([SensitiveThrottle])
def member_send_verification(request):
    from notifications.handlers import send_verification_email

    if request.member.email_verified_at:
        return Response({"message": "Your email is already verified."})
    send_verification_email(request.member)
    return Response({"message": "Verification email sent."})


@api_view(["GET"])
@permission_classes([IsMember])
def referrals(request):
    return paginated(request, network.sponsor_team(request.member, level=1), s.team_row)


@api_view(["GET"])
@permission_classes([IsMember])
def sponsor_genealogy(request):
    level = int_param(request, "level", 0, 0, 100)
    queryset = network.sponsor_team(request.member, level=level or None)
    status = request.query_params.get("activated")
    if status in ("yes", "no"):
        queryset = queryset.filter(member__activated_at__isnull=status == "no")
    search = request.query_params.get("member_id", "").strip()
    if search:
        queryset = queryset.filter(member__member_id__iexact=search)
    base = request.member.sponsor_node.depth

    def row(node):
        return {**s.team_row(node), "level": node.depth - base, "sponsor_id": node.sponsor.member_id}

    return paginated(request, queryset, row)


# --- binary network ------------------------------------------------------------------------------
@api_view(["GET"])
@permission_classes([IsMember])
def binary_tree(request):
    target_id = request.query_params.get("member", "").strip().upper() or request.member.member_id
    target = Member.objects.filter(member_id=target_id).first()
    tree = (
        network.binary_tree(request.member, target, int_param(request, "depth", 2, 1, network.MAX_TREE_DEPTH))
        if target
        else None
    )
    if tree is None:
        # Same answer for "does not exist" and "not in your team".
        raise BusinessError("No such member in your binary team.", code="not_found")
    return Response(tree)


@api_view(["GET"])
@permission_classes([IsMember])
def binary_descendants(request):
    side = request.query_params.get("side", "")
    queryset = network.placement_descendants(
        request.member,
        max_row=int_param(request, "row", 0, 0, 1000) or None,
        side=side if side in ("L", "R") else "",
    )
    base = BinaryPosition.objects.get(member=request.member).depth
    return paginated(request, queryset, lambda p: s.placement_row(p, base))


@api_view(["GET"])
@permission_classes([IsMember])
def row_progress(request):
    version = active_version()
    if version is None or not version.rows_enabled:
        return Response({"plan": None, "rows": []})
    stored = {
        p.row_number: p for p in RowProgress.objects.filter(member=request.member, version=version)
    }
    rewards = {
        e.row_number: e
        for e in RowEntitlement.objects.filter(member=request.member, status="granted").select_related("commission")
    }
    rows = []
    for rule in version.row_rules.all():
        progress = stored.get(rule.row_number)
        required = rule.required_positions
        qualified = progress.qualified if progress else 0
        reward = rewards.get(rule.row_number)
        rows.append(
            {
                "row": rule.row_number,
                "required": required,
                "occupied": progress.occupied if progress else 0,
                "qualified": qualified,
                "pending": max((progress.occupied if progress else 0) - qualified, 0),
                "missing": max(required - (progress.occupied if progress else 0), 0),
                "percent": min(qualified * 100 // required, 100),
                "completed_at": progress.completed_at.isoformat() if progress and progress.completed_at else None,
                "criterion": rule.get_criterion_display(),
                "reward_type": rule.reward_type,
                "reward_amount": rule.reward_amount,
                "rewarded": reward is not None,
            }
        )
    return Response({"plan": str(version), "rows": rows})


# --- earnings and wallets --------------------------------------------------------------------------
@api_view(["GET"])
@permission_classes([IsMember])
def commission_list(request):
    queryset = commissions_for(request.member)
    kind = request.query_params.get("kind")
    if kind in CommissionKind.values:
        queryset = queryset.filter(kind=kind)
    return paginated(request, queryset, s.commission)


@api_view(["GET"])
@permission_classes([IsMember])
def cash_wallet(request):
    return Response({key: s.money(value) for key, value in cash.wallet_summary(request.member).items()})


@api_view(["GET"])
@permission_classes([IsMember])
def cash_statement(request):
    return paginated(request, cash.statement(request.member), s.statement_line)


@api_view(["GET"])
@permission_classes([IsMember])
def token_wallet(request):
    return Response(token_selectors.summary(request.member))


@api_view(["GET"])
@permission_classes([IsMember])
def token_statement(request):
    return paginated(request, token_selectors.statement(request.member), s.token_line)


# --- withdrawals -----------------------------------------------------------------------------------
@api_view(["GET", "POST"])
@permission_classes([IsMember])
@throttle_classes([SensitiveThrottle])
def payout_list(request):
    if request.method == "GET":
        queryset = PayoutRequest.objects.filter(member=request.member).select_related("settlement")
        return paginated(request, queryset, s.payout)
    data = valid(s.PayoutInput, request)
    item = payouts.request_payout(
        request.member,
        amount_paise=data["amount"],
        bank_account_id=data["bank_account"],
        idempotency_key=data["idempotency_key"],
        request=request._request,
    )
    return Response({**s.payout(item), "message": f"Withdrawal {item.reference} submitted."}, status=201)


@api_view(["GET"])
@permission_classes([IsMember])
def payout_quote(request):
    from rest_framework.exceptions import ValidationError

    try:
        amount = s.RupeeField().run_validation(request.query_params.get("amount"))
    except (ValidationError, ValueError) as exc:
        raise BusinessError("Enter a valid amount.", code="invalid_amount") from exc
    figures = payouts.quote(amount)
    return Response({key: s.money(getattr(figures, key)) for key in ("amount", "fee", "tax", "net")})


@api_view(["POST"])
@permission_classes([IsMember])
def payout_cancel(request, payout_id: int):
    item = payouts.cancel_by_member(payout_id, request.member, request=request._request)
    return Response({**s.payout(item), "message": "Withdrawal cancelled and returned to your wallet."})


@api_view(["GET", "POST"])
@permission_classes([IsMember])
@throttle_classes([SensitiveThrottle])
def bank_accounts(request):
    if request.method == "GET":
        queryset = request.member.bank_accounts.exclude(status="removed")
        return paginated(request, queryset, s.bank_account)
    account = payouts.add_bank_account(request.member, request=request._request, **valid(s.BankAccountInput, request))
    return Response({**s.bank_account(account), "message": "Bank account saved for verification."}, status=201)


@api_view(["DELETE", "POST"])
@permission_classes([IsMember])
def bank_account_remove(request, account_id: int):
    payouts.remove_bank_account(request.member, account_id, request=request._request)
    return Response({"message": "Bank account removed."})


# --- catalogue and orders --------------------------------------------------------------------------
@api_view(["GET"])
@permission_classes([AllowAny])
def product_list(request):
    queryset = (
        Product.objects.filter(is_active=True, category__is_active=True)
        .select_related("category")
        .prefetch_related("images", "variants")
        .order_by("-id")
    )
    search = request.query_params.get("q", "").strip()[:100]
    if search:
        queryset = queryset.filter(Q(name__icontains=search) | Q(category__name__icontains=search))
    category = request.query_params.get("category", "").strip()
    if category:
        queryset = queryset.filter(category__slug=category)
    return paginated(request, queryset, s.product)


def _own_orders(user):
    return Order.objects.filter(customer_profile__user=user).order_by("-created_at")


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def order_list(request):
    return paginated(request, _own_orders(request.user), s.order)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def order_detail(request, order_id: int):
    item = _own_orders(request.user).prefetch_related("items__product").filter(pk=order_id).first()
    if item is None:
        raise not_found("Order")
    return Response(s.order(item, detail=True))


# --- notifications and support ---------------------------------------------------------------------
@api_view(["GET"])
def notification_list(request):
    def shape(n):
        return {"id": n.pk, "title": n.title, "body": n.body, "read": n.is_read, "at": n.created_at.isoformat()}

    return paginated(request, Notification.objects.filter(user=request.user), shape)


@api_view(["POST"])
def notification_read(request):
    queryset = Notification.objects.filter(user=request.user, is_read=False)
    if not isinstance(request.data, dict):
        raise BusinessError("Send a notification id, or nothing to mark all as read.", code="validation_error")
    identifier = request.data.get("id")
    if identifier is not None:
        # An id that is not a number matches nothing, rather than marking everything.
        queryset = queryset.filter(pk=to_int(identifier, -1))
    return Response({"updated": queryset.update(is_read=True)})


def _ticket(t) -> dict:
    return {
        "id": t.pk,
        "number": t.number,
        "subject": t.subject,
        "category": t.category,
        "status": t.status,
        "updated_at": t.updated_at.isoformat(),
    }


@api_view(["GET", "POST"])
@throttle_classes([SensitiveThrottle])
def ticket_list(request):
    if request.method == "GET":
        return paginated(request, SupportTicket.objects.filter(user=request.user), _ticket)
    ticket = support.open_ticket(request.user, **valid(s.TicketInput, request))
    return Response(
        {**_ticket(ticket), "redirect": reverse("portal:ticket", args=[ticket.pk])}, status=201
    )


def _own_ticket(request, ticket_id: int) -> SupportTicket:
    ticket = SupportTicket.objects.filter(pk=ticket_id, user=request.user).first()
    if ticket is None:
        raise not_found("Request")
    return ticket


@api_view(["GET"])
def ticket_detail(request, ticket_id: int):
    ticket = _own_ticket(request, ticket_id)
    messages = [
        {"from_staff": m.from_staff, "body": m.body, "at": m.created_at.isoformat()} for m in ticket.messages.all()
    ]
    return Response({**_ticket(ticket), "messages": messages})


@api_view(["POST"])
@throttle_classes([SensitiveThrottle])
def ticket_reply(request, ticket_id: int):
    ticket = _own_ticket(request, ticket_id)
    support.reply(ticket, author=request.user, body=valid(s.ReplyInput, request)["body"], from_staff=False)
    return Response({"message": "Reply sent."}, status=201)


# --- administration -----------------------------------------------------------------------------
@api_view(["GET"])
@permission_classes([admin_permission("members_view")])
def admin_members(request):
    queryset = Member.objects.all()
    search = request.query_params.get("q", "").strip()[:100]
    if search:
        queryset = queryset.filter(
            Q(member_id__iexact=search) | Q(full_name__icontains=search) | Q(email__iexact=search) | Q(mobile=search)
        )
    return paginated(request, queryset, s.member_profile)


@api_view(["GET"])
@permission_classes([admin_permission("members_view")])
def admin_binary_tree(request):
    target_id = request.query_params.get("member", "").strip().upper()
    target = (
        Member.objects.filter(member_id=target_id).first()
        if target_id
        else Member.objects.filter(is_root=True).first()
    )
    tree = (
        network.binary_tree(None, target, int_param(request, "depth", 2, 1, network.MAX_TREE_DEPTH))
        if target
        else None
    )
    if tree is None:
        raise not_found("Member")
    return Response(tree)


@api_view(["GET"])
@permission_classes([admin_permission("reports_view")])
def admin_summary(request):
    from dashboard.metrics import platform_summary

    return Response(platform_summary())


@api_view(["GET"])
@permission_classes([admin_permission("audit_view")])
def admin_audit(request):
    queryset = AuditLog.objects.all()
    action = request.query_params.get("action", "").strip()
    if action:
        queryset = queryset.filter(action__startswith=action[:80])

    def shape(entry):
        return {
            "id": entry.pk,
            "at": entry.created_at.isoformat(),
            "actor": entry.actor_label or "system",
            "action": entry.action,
            "entity": f"{entry.entity_type}:{entry.entity_id}",
            "before": entry.before,
            "after": entry.after,
            "reason": entry.reason,
            "request_id": entry.request_id,
        }

    return paginated(request, queryset, shape)
