"""Safety net: no administrator write goes unrecorded."""

from __future__ import annotations

from audit import services as audit

_READ_ONLY = {"GET", "HEAD", "OPTIONS", "TRACE"}
_AREAS = ("/dashboard/", "/admin/")


class AdminWriteAuditMiddleware:
    """
    Views record what they change, with before and after values. This catches the write that a view
    forgot to record (or a future screen written without it): a successful POST, PUT, PATCH or DELETE in
    the admin area that wrote no audit entry gets a generic one, so the action is always attributable.
    Failed or refused requests are not writes and are left alone.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in _READ_ONLY or not request.path.startswith(_AREAS):
            return self.get_response(request)
        token = audit.start_tracking()
        try:
            response = self.get_response(request)
        finally:
            written = audit.stop_tracking(token)
        user = getattr(request, "user", None)
        succeeded = 200 <= response.status_code < 400
        if not written and succeeded and user is not None and user.is_authenticated and "/login" not in request.path:
            audit.record(
                action="admin.write",
                request=request,
                reason=f"{request.method} {request.path}"[:200],
                after={"fields": sorted(request.POST.keys())[:40], "status": response.status_code},
            )
        return response
