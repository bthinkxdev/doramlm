"""Errors that are safe to show to the person who caused them."""


class BusinessError(Exception):
    """A business rule rejected the operation. The message is user-facing."""

    code = "business_rule"

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
