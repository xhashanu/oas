export const STATUS_LABELS: Record<string, string> = {
  // Email / contact verification
  verified: "Verified email",
  risky: "Risky address",
  guess: "Best guess",
  unverified: "Not checked",
  invalid: "Invalid email",

  // Severities
  critical: "Critical",
  high: "High",
  medium: "Medium",
  low: "Low",
  info: "Info",

  // Outreach & workflow lifecycle
  qualified: "Qualified",
  approved: "Ready to run",
  sent: "Sent",
  completed: "Completed",
  achieved: "Goal reached",
  replied: "Replied",
  positive: "Interested",
  active: "Active",
  merged: "Merged",
  resolved: "Resolved",
  succeeded: "Completed",
  clean: "Clean",
  ok: "OK",
  needs_review: "Needs review",
  pending: "Waiting",
  pending_review: "Waiting for review",
  queued: "Queued",
  queued_send: "Queued to send",
  running: "Running",
  open: "Open",
  in_progress: "In progress",
  pr_opened: "Fix PR opened",
  rejected: "Skipped",
  bounced: "Bounced",
  suppressed: "Do not contact",
  failed: "Failed",
  resolved_failed: "Resolved error",
  dead_letter: "Stopped after retries",
  wontfix: "Not fixing",
  paused: "Paused",
  cancelled: "Cancelled",
  new: "New",

  // Backlink action statuses & link types
  discovered: "Found",
  pending_approval: "Waiting for approval",
  needs_human_action: "Needs your help",
  submitted: "Submitted",
  verified_live: "Link is live",
  dofollow: "Standard link (dofollow)",
  canonical: "Canonical link",
  nofollow: "Tagged link (nofollow)",
  ugc: "Community link (UGC)",
  missing: "Link not found",
  unreachable: "Page unreachable",
  github_awesome: "GitHub list",

  // Website access & login states
  logged_in: "Signed in (auto)",
  public_supported: "Open form (auto)",
  login_required: "Needs login",
  unclassified: "Not checked yet",
  blocked: "Blocked",
  ip_blocked: "Blocked by site",
  discarded: "Discarded",
  broken_site: "Broken site",

  // Saved credential verification states
  manual_verified: "Confirmed by you",
  live_verified: "Verified live",
  needs_attention: "Needs attention",
  suspended: "Paused",

  // Reply triage & classification
  triaged: "Reviewed",
  handled: "Handled",
  ignored: "Ignored",
  question: "Question",
  feature_request: "Feature request",
  opt_out: "Unsubscribed",
  hard_bounce: "Invalid address (bounced)",
  soft_bounce: "Temporary bounce",
  ooo: "Out of office",

  // Agent status
  idle: "Ready",
  thinking: "Planning",
  working: "Working",
  in_meeting: "In team review",
  waiting_human: "Waiting on you",
  error: "Error",
};

const FUNNEL_LABELS: Record<string, string> = {
  directory_launchpad: "Directories & launchpads",
  contact_form: "Website contact forms",
  github_pr: "GitHub resource lists",
  brand_profile: "Brand profiles",
  canonical_syndication: "Article syndication",
  social_post: "Social posts",
  community_comment: "Community tips & comments",
  package_registry: "Developer registries",
  broken_link: "Broken-link outreach",
  brand_mention: "Brand mention outreach",
  resource_list: "Resource page outreach",
  competitor_resource: "Competitor list outreach",
  press_release: "Press & media pitches",
};

const SITE_TYPE_LABELS: Record<string, string> = {
  profile_creation: "User or company profile",
  profile_backlink: "Profile with website link",
  directory_listing: "Tool directory listing",
  contact_form: "Website contact form",
  social_post: "Social feed post",
  guest_post: "Article or guest post",
  comment_tip: "Article comment or tool tip",
  package_registry: "Package registry listing",
};

const AUTH_METHOD_LABELS: Record<string, string> = {
  email_otp: "Email code",
  password: "Email & password",
  magic_link: "Email sign-in link",
  oauth: "Google / social sign-in",
  google_sso: "Google Sign-In",
  email_otp_or_magic_link: "Email code or link",
  email_password_login: "Email & password",
};

const MILESTONE_LABELS: Record<string, string> = {
  completed: "Submitted",
  profile_saved: "Profile saved",
  submitted: "Form submitted",
  logged_in: "Signed in",
  account_registered: "Account created",
  otp_verified: "Email code confirmed",
  needs_google_login: "Waiting for Google Sign-In",
  needs_human_action: "Waiting for your help",
  owner_takeover: "Paused for you",
};

export function formatStatusLabel(raw: string | null | undefined): string {
  if (!raw) return "Unknown";
  const key = raw.trim().toLowerCase();
  if (STATUS_LABELS[key]) return STATUS_LABELS[key];
  const spaced = key.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function formatFunnelLabel(raw: string | null | undefined): string {
  if (!raw) return "General";
  const key = raw.trim().toLowerCase();
  if (FUNNEL_LABELS[key]) return FUNNEL_LABELS[key];
  const spaced = key.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function formatSiteTypeLabel(raw: string | null | undefined): string {
  if (!raw) return "Website submission";
  const key = raw.trim().toLowerCase();
  if (SITE_TYPE_LABELS[key]) return SITE_TYPE_LABELS[key];
  const spaced = key.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function formatAuthMethodLabel(raw: string | null | undefined): string {
  if (!raw) return "Standard sign-in";
  const key = raw.trim().toLowerCase();
  if (AUTH_METHOD_LABELS[key]) return AUTH_METHOD_LABELS[key];
  const spaced = key.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

const ACTION_TYPE_LABELS: Record<string, string> = {
  browser_form: "Automated form",
  directory_submit: "Directory submission",
  profile_create: "Profile setup",
  github_pr: "GitHub pull request",
  email: "Outreach email",
  article_publish: "Article publish",
  social_post: "Social post",
  manual: "Manual task",
};

const HUMAN_REASON_LABELS: Record<string, string> = {
  captcha: "Security check (CAPTCHA)",
  google_sso: "Google Sign-In needed",
  login_or_otp: "Sign-in or email code needed",
  external_verify: "Verify via email or phone",
  file_upload: "Logo or file upload needed",
  password_needed: "Password setup needed",
  robots_or_manual: "Needs manual submission",
  safety_warning: "Stopped for safety review",
  timeout_or_paused: "Page timed out — check needed",
  manual_check: "Manual check needed",
};

export function formatActionTypeLabel(raw: string | null | undefined): string {
  if (!raw) return "Automated task";
  const key = raw.trim().toLowerCase();
  if (ACTION_TYPE_LABELS[key]) return ACTION_TYPE_LABELS[key];
  const spaced = key.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function formatHumanReasonLabel(raw: string | null | undefined): string {
  if (!raw) return "Your review needed";
  const key = raw.trim().toLowerCase();
  if (HUMAN_REASON_LABELS[key]) return HUMAN_REASON_LABELS[key];
  if (key.includes("captcha")) return "Security check (CAPTCHA)";
  if (key.includes("google")) return "Google Sign-In needed";
  if (key.includes("otp") || key.includes("login")) return "Sign-in or email code needed";
  const spaced = key.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function formatMilestoneLabel(raw: string | null | undefined): string {
  if (!raw) return "Updated";
  const key = raw.trim().toLowerCase();
  if (MILESTONE_LABELS[key]) return MILESTONE_LABELS[key];
  const spaced = key.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}
