from __future__ import annotations

from django.db import transaction

from core.exceptions import BusinessError
from events.services import publish
from support.models import SupportTicket, TicketCategory, TicketMessage, TicketStatus


def _body(text: str) -> str:
    text = (text or "").strip()
    if len(text) < 3:
        raise BusinessError("Write your message.")
    if len(text) > 4000:
        raise BusinessError("Please keep the message under 4000 characters.")
    return text


@transaction.atomic
def open_ticket(user, *, subject: str, category: str, body: str, order=None) -> SupportTicket:
    if category not in TicketCategory.values:
        raise BusinessError("Choose a category.")
    if len(subject.strip()) < 3:
        raise BusinessError("Add a short subject.")
    if SupportTicket.objects.filter(user=user, status=TicketStatus.OPEN).count() >= 10:
        raise BusinessError("You have several open requests already. Reply to one of those.")
    ticket = SupportTicket.objects.create(user=user, subject=subject.strip()[:150], category=category, order=order)
    TicketMessage.objects.create(ticket=ticket, author=user, body=_body(body))
    return ticket


@transaction.atomic
def reply(ticket: SupportTicket, *, author, body: str, from_staff: bool, resolve: bool = False) -> TicketMessage:
    locked = SupportTicket.objects.select_for_update().get(pk=ticket.pk)
    if not from_staff and locked.user_id != author.pk:
        raise BusinessError("Request not found.", code="not_found")
    message = TicketMessage.objects.create(ticket=locked, author=author, from_staff=from_staff, body=_body(body))
    if resolve:
        locked.status = TicketStatus.RESOLVED
    else:
        locked.status = TicketStatus.ANSWERED if from_staff else TicketStatus.OPEN
    locked.save(update_fields=["status", "updated_at"])
    if from_staff:
        publish("support.replied", {"message_id": message.pk}, dedupe_key=f"ticket-message:{message.pk}")
    return message
