"""Typed domain exceptions for OAS v2.0."""

from __future__ import annotations

from datetime import datetime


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


class GitHubPermissionError(PolicyDeniedError):
    """Raised when GitHub rejects a fork/PR operation due to token scopes or repo policy."""

    def __init__(
        self,
        code: str,
        reason: str,
        *,
        repo_slug: str | None = None,
        default_branch: str | None = None,
        status_code: int = 403,
    ) -> None:
        self.repo_slug = repo_slug
        self.default_branch = default_branch
        super().__init__(code=code, reason=reason, status_code=status_code)


class QuietHoursError(PolicyDeniedError):
    """Raised when sending is deferred due to configured recipient quiet hours."""

    def __init__(self, reason: str, *, next_eligible_at: datetime) -> None:
        self.next_eligible_at = next_eligible_at
        super().__init__(code="QUIET_HOURS_ACTIVE", reason=reason, status_code=403)


class TransientVerificationError(OASError):
    """Raised when an external email verification provider hits a transient 5xx or timeout."""


class WorkspaceAuthError(OASError):
    """Raised when Workspace OAuth or token refresh fails."""


class ExternalRateLimitError(OASError):
    """Raised when Google Workspace or search APIs enforce rate limits (429/403)."""

    def __init__(self, message: str, retry_after_seconds: int = 300) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(message)


class SSRFBlockedError(OASError):
    """Raised when SafeHttpClient blocks an unsafe target URL or IP."""


class BrowserBusyHumanError(OASError):
    """Raised when a worker defers a browser_use job because the human owner holds the browser lease."""

    def __init__(self, reason: str, *, next_eligible_at: datetime) -> None:
        self.next_eligible_at = next_eligible_at
        self.reason = reason
        super().__init__(reason)


class TabBudgetExhaustedError(OASError):
    """Raised when shared browser bot or human tab pool has reached its configured maximum."""

    def __init__(self, reason: str, *, next_eligible_at: datetime) -> None:
        self.next_eligible_at = next_eligible_at
        self.reason = reason
        super().__init__(reason)


class ProxyUnreachableError(OASError):
    """Raised when a fail-closed residential/mobile browser proxy upstream is unreachable."""

    def __init__(self, reason: str, *, next_eligible_at: datetime) -> None:
        self.next_eligible_at = next_eligible_at
        self.reason = reason
        super().__init__(reason)


class LlmUnavailableError(OASError):
    """Raised when browser-use LLM endpoint is unreachable or timing out (no-penalty deferral)."""

    def __init__(self, reason: str, *, next_eligible_at: datetime) -> None:
        self.next_eligible_at = next_eligible_at
        self.reason = reason
        super().__init__(reason)
