"""Domain enums, warmup caps, and Google Workspace OAuth scope presets."""

from __future__ import annotations

from enum import StrEnum


class AccountAuthType(StrEnum):
    OAUTH2_INTERNAL = "oauth2_internal"
    SERVICE_ACCOUNT_DWD = "service_account_dwd"


class AccountRole(StrEnum):
    OUTREACH = "outreach"
    WORKSPACE_OPS = "workspace_ops"
    BOTH = "both"


class AccountStatus(StrEnum):
    ACTIVE = "active"
    NEEDS_REAUTH = "needs_reauth"
    PAUSED = "paused"
    REVOKED = "revoked"


class WarmupPhase(StrEnum):
    WEEK_1 = "week_1"
    WEEK_2 = "week_2"
    WEEK_3_PLUS = "week_3_plus"


class AutonomyTier(StrEnum):
    TIER1 = "tier1"
    TIER2 = "tier2"
    TIER3 = "tier3"


class ProspectStatus(StrEnum):
    DISCOVERED = "discovered"
    NEEDS_REVIEW = "needs_review"
    QUALIFIED = "qualified"
    DRAFTED = "drafted"
    CONTACTED = "contacted"
    REPLIED = "replied"
    WON = "won"
    SUPPRESSED = "suppressed"
    DISQUALIFIED = "disqualified"


class DraftStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    QUEUED_SEND = "queued_send"
    REJECTED = "rejected"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    SUPERSEDED = "superseded"
    CANCELLED = "cancelled"


class EmailStatus(StrEnum):
    SENDING = "sending"
    SENT = "sent"
    BOUNCED_SOFT = "bounced_soft"
    BOUNCED_HARD = "bounced_hard"
    FAILED = "failed"


class ReplyClassification(StrEnum):
    UNCLASSIFIED = "unclassified"
    OPT_OUT = "opt_out"
    HARD_BOUNCE = "hard_bounce"
    SOFT_BOUNCE = "soft_bounce"
    POSITIVE = "positive"
    QUESTION = "question"
    FEATURE_REQUEST = "feature_request"
    OOO = "ooo"
    OTHER = "other"


class ReplyStatus(StrEnum):
    NEW = "new"
    TRIAGED = "triaged"
    HANDLED = "handled"
    IGNORED = "ignored"


class ReplyAction(StrEnum):
    SUPPRESS = "suppress"
    LOG_WIN = "log_win"
    INVOKE_UPDATER = "invoke_updater"
    DRAFT_HUMAN_REPLY = "draft_human_reply"
    IGNORE = "ignore"


class SuppressionEntryType(StrEnum):
    EMAIL = "email"
    DOMAIN = "domain"


class SuppressionReason(StrEnum):
    OPT_OUT = "opt_out"
    HARD_BOUNCE = "hard_bounce"
    POLICY = "policy"
    MANUAL = "manual"
    COMPLAINT = "complaint"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"
    CANCELLED = "cancelled"


class OutboxEventStatus(StrEnum):
    PENDING = "pending"
    DISPATCHED = "dispatched"
    FAILED = "failed"


WARMUP_CAPS: dict[WarmupPhase, int] = {
    WarmupPhase.WEEK_1: 10,
    WarmupPhase.WEEK_2: 25,
    WarmupPhase.WEEK_3_PLUS: 50,
}

TIER_MAX_PR_PAGES: dict[AutonomyTier, int] = {
    AutonomyTier.TIER1: 250,
    AutonomyTier.TIER2: 1000,
    AutonomyTier.TIER3: 5000,
}

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
CALENDAR_READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
SHEETS_READONLY_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"

ROLE_SCOPE_PRESETS: dict[AccountRole, tuple[str, ...]] = {
    AccountRole.OUTREACH: (
        GMAIL_SEND_SCOPE,
        GMAIL_READONLY_SCOPE,
        GMAIL_MODIFY_SCOPE,
    ),
    AccountRole.WORKSPACE_OPS: (
        GMAIL_READONLY_SCOPE,
        DRIVE_READONLY_SCOPE,
        CALENDAR_READONLY_SCOPE,
        SHEETS_READONLY_SCOPE,
    ),
    AccountRole.BOTH: (
        GMAIL_SEND_SCOPE,
        GMAIL_READONLY_SCOPE,
        GMAIL_MODIFY_SCOPE,
        DRIVE_READONLY_SCOPE,
        CALENDAR_READONLY_SCOPE,
        SHEETS_READONLY_SCOPE,
    ),
}
