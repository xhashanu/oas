"""Typed domain exceptions for OAS v2.0."""

from __future__ import annotations


class OASError(Exception):
    """Base exception for all OAS domain and application errors."""


class NotFoundError(OASError):
    """Raised when a requested entity does not exist."""


class ConflictError(OASError):
    """Raised when an idempotency or state-transition conflict occurs."""


class ValidationError(OASError):
    """Raised when domain or input invariants fail."""


class PolicyDeniedError(OASError):
    """Raised when GuardrailPolicyEngine denies an action."""

    def __init__(self, code: str, reason: str, status_code: int = 403) -> None:
        self.code = code
        self.reason = reason
        self.status_code = status_code
        super().__init__(f"[{code}] {reason}")


class WorkspaceAuthError(OASError):
    """Raised when Workspace OAuth or token refresh fails."""


class ExternalRateLimitError(OASError):
    """Raised when Google Workspace or search APIs enforce rate limits (429/403)."""

    def __init__(self, message: str, retry_after_seconds: int = 300) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(message)


class SSRFBlockedError(OASError):
    """Raised when SafeHttpClient blocks an unsafe target URL or IP."""
