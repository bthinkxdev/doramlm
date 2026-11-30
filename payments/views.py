"""Server-to-server payment notifications."""

from __future__ import annotations

import json
import logging

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from payments.services import handle_razorpay_webhook_event, verify_razorpay_webhook_signature

logger = logging.getLogger(__name__)


@csrf_exempt
@require_POST
def razorpay_webhook_view(request: HttpRequest) -> HttpResponse:
    """Authenticated purely by the Razorpay signature over the raw request body."""
    signature = request.headers.get("X-Razorpay-Signature", "")
    if not verify_razorpay_webhook_signature(payload=request.body, signature=signature):
        logger.warning("Rejected Razorpay webhook: invalid or missing signature.")
        return JsonResponse({"status": "invalid_signature"}, status=400)
    event_id = request.headers.get("X-Razorpay-Event-Id", "")
    if not event_id or len(event_id) > 80:
        logger.warning("Rejected Razorpay webhook: missing event id.")
        return JsonResponse({"status": "missing_event_id"}, status=400)
    try:
        event_data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        event_data = None
    if not isinstance(event_data, dict):
        logger.warning("Rejected Razorpay webhook: malformed body. event_id=%s", event_id)
        return JsonResponse({"status": "malformed_payload"}, status=400)
    event, created = handle_razorpay_webhook_event(
        event_id=event_id, event_type=str(event_data.get("event", ""))[:60], event_data=event_data
    )
    return JsonResponse({"status": event.status, "duplicate": not created}, status=200)
