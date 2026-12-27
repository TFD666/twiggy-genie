class CommerceError(Exception):
    """An expected failure. The message is plain English and safe to show a user."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
