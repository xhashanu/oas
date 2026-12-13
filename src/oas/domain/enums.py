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
    FULL_AUTOPILOT = "full_autopilot"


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


class LinkStatus(StrEnum):
    PENDING = "pending"
    LIVE = "live"
    NOFOLLOW = "nofollow"
    MISSING = "missing"
    UNREACHABLE = "unreachable"


class BacklinkFunnel(StrEnum):
    BROKEN_LINK = "broken_link"
    BRAND_PROFILE = "brand_profile"
    DIRECTORY_LAUNCHPAD = "directory_launchpad"
    CONTACT_FORM = "contact_form"
    GITHUB_AWESOME = "github_awesome"
    DEV_MARKETPLACE = "dev_marketplace"
    EMBED_WIDGET = "embed_widget"
    LISTICLE_ROUNDUP = "listicle_roundup"
    DIGITAL_PR = "digital_pr"
    WIKI_CITATION = "wiki_citation"
    DATASET_MAGNET = "dataset_magnet"
    SYNDICATION_RECLAIM = "syndication_reclaim"


class BacklinkActionType(StrEnum):
    BROWSER_FORM = "browser_form"
    DIRECTORY_SUBMIT = "directory_submit"
    PROFILE_CREATE = "profile_create"
    GITHUB_PR = "github_pr"
    EMAIL_OUTREACH = "email_outreach"
    API_SYNDICATE = "api_syndicate"
    DATASET_PUBLISH = "dataset_publish"
    WIDGET_EMBED = "widget_embed"
    HUMAN_CHECKLIST = "human_checklist"


BROWSER_DRIVEN_BACKLINK_ACTION_TYPES: frozenset[str] = frozenset(
    {
        BacklinkActionType.BROWSER_FORM.value,
        BacklinkActionType.DIRECTORY_SUBMIT.value,
        BacklinkActionType.PROFILE_CREATE.value,
    }
)


class BacklinkActionStatus(StrEnum):
    DISCOVERED = "discovered"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    NEEDS_HUMAN_ACTION = "needs_human_action"
    SUBMITTED = "submitted"
    VERIFIED_LIVE = "verified_live"
    REJECTED = "rejected"
    FAILED = "failed"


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


class EmailVerificationStatus(StrEnum):
    VERIFIED = "verified"
    RISKY = "risky"
    GUESS = "guess"
    INVALID = "invalid"


class SuppressionEntryType(StrEnum):
    EMAIL = "email"
    DOMAIN = "domain"


class SuppressionReason(StrEnum):
    OPT_OUT = "opt_out"
    HARD_BOUNCE = "hard_bounce"
    INVALID_VERIFICATION = "invalid_verification"
    POLICY = "policy"
    MANUAL = "manual"
    IP_BLOCKED = "ip_blocked"
    DISCARDED = "discarded"
    BROKEN_SITE = "broken_site"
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


class GoalCadence(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"
    MILESTONE = "milestone"


class GoalType(StrEnum):
    AUTOMATED_METRIC = "automated_metric"
    CODEBASE_PR = "codebase_pr"
    BUG_FIX = "bug_fix"
    OUTREACH = "outreach"
    MANUAL = "manual"


class GoalStatus(StrEnum):
    ACTIVE = "active"
    ACHIEVED = "achieved"
    MISSED = "missed"
    PAUSED = "paused"


class BugSource(StrEnum):
    MANUAL = "manual"
    GITHUB = "github"
    GSC_ANOMALY = "gsc_anomaly"
    GA4_ANOMALY = "ga4_anomaly"
    SEO_AUDIT = "seo_audit"
    HERMES = "hermes"


class BugSeverity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class BugStatus(StrEnum):
    OPEN = "open"
    TRIAGED = "triaged"
    IN_PROGRESS = "in_progress"
    PR_OPENED = "pr_opened"
    RESOLVED = "resolved"
    WONTFIX = "wontfix"


class CodebasePrStatus(StrEnum):
    DRAFT = "draft"
    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"


class CodebasePrSource(StrEnum):
    OAS_UPDATER = "oas_updater"
    GITHUB = "github"
    GITHUB_AWESOME = "github_awesome"
    HERMES = "hermes"


class WorkspaceBindingType(StrEnum):
    CALENDAR_GOALS = "calendar_goals"
    SHEET_MASTER = "sheet_master"
    GA4_PROPERTY = "ga4_property"
    GSC_SITE = "gsc_site"


class TargetDomainSiteType(StrEnum):
    DIRECTORY = "directory"
    EDU = "edu"
    BLOG = "blog"
    GITHUB = "github"
    MEDIA = "media"
    SAAS = "saas"
    WEBSITE = "website"


class TargetDomainStatus(StrEnum):
    DISCOVERED = "discovered"
    ACTIVE = "active"
    ENGAGED = "engaged"
    WON = "won"
    SUPPRESSED = "suppressed"


class SiteAuthState(StrEnum):
    UNCLASSIFIED = "unclassified"
    LOGGED_IN = "logged_in"
    PUBLIC_SUPPORTED = "public_supported"
    LOGIN_REQUIRED = "login_required"
    BLOCKED = "blocked"


class CredentialAuthMethod(StrEnum):
    EMAIL_OTP = "email_otp"
    PASSWORD = "password"
    MAGIC_LINK = "magic_link"
    OAUTH = "oauth"


class CredentialVerificationStatus(StrEnum):
    UNVERIFIED = "unverified"
    MANUAL_VERIFIED = "manual_verified"
    LIVE_VERIFIED = "live_verified"
    NEEDS_ATTENTION = "needs_attention"
    SUSPENDED = "suspended"


WARMUP_CAPS: dict[WarmupPhase, int] = {
    WarmupPhase.WEEK_1: 10,
    WarmupPhase.WEEK_2: 25,
    WarmupPhase.WEEK_3_PLUS: 50,
}

TIER_MAX_PR_PAGES: dict[AutonomyTier, int] = {
    AutonomyTier.TIER1: 250,
    AutonomyTier.TIER2: 1000,
    AutonomyTier.TIER3: 5000,
    AutonomyTier.FULL_AUTOPILOT: 5000,
}

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
CALENDAR_READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar"
SHEETS_READONLY_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
ANALYTICS_READONLY_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
WEBMASTERS_READONLY_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
GOOGLE_ADS_SCOPE = "https://www.googleapis.com/auth/adwords"
INDEXING_SCOPE = "https://www.googleapis.com/auth/indexing"

ROLE_SCOPE_PRESETS: dict[AccountRole, tuple[str, ...]] = {
    AccountRole.OUTREACH: (
        GMAIL_SEND_SCOPE,
        GMAIL_READONLY_SCOPE,
        GMAIL_MODIFY_SCOPE,
    ),
    AccountRole.WORKSPACE_OPS: (
        GMAIL_READONLY_SCOPE,
        DRIVE_READONLY_SCOPE,
        CALENDAR_SCOPE,
        SHEETS_SCOPE,
        ANALYTICS_READONLY_SCOPE,
        WEBMASTERS_READONLY_SCOPE,
        GOOGLE_ADS_SCOPE,
        INDEXING_SCOPE,
    ),
    AccountRole.BOTH: (
        GMAIL_SEND_SCOPE,
        GMAIL_READONLY_SCOPE,
        GMAIL_MODIFY_SCOPE,
        DRIVE_READONLY_SCOPE,
        CALENDAR_SCOPE,
        SHEETS_SCOPE,
        ANALYTICS_READONLY_SCOPE,
        WEBMASTERS_READONLY_SCOPE,
        GOOGLE_ADS_SCOPE,
        INDEXING_SCOPE,
    ),
}
