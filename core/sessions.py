"""Visitors who are not signed in are told apart by their session."""

from __future__ import annotations

from django.http import HttpRequest


def live_session_key(request: HttpRequest) -> str:
    """
    The key of a session that really exists, creating one when needed.

    A browser can still hold the cookie of a session that has expired or been removed. Until the
    session is read, that old key looks usable; reading it empties the key, and anything saved
    "for this visitor" afterwards would have no owner.
    """
    request.session.keys()  # reads the session, dropping a key that no longer exists
    if not request.session.session_key:
        request.session.create()
    return request.session.session_key
