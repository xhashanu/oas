export type AccountRole = "outreach" | "workspace_ops" | "both";
export type WarmupPhase = "week_1" | "week_2" | "week_3_plus";
export type ReplyAction =
  | "suppress"
  | "log_win"
  | "invoke_updater"
  | "draft_human_reply"
  | "ignore";

export interface WorkspaceAccount {
  id: number;
  label: string;
  auth_type: string;
  account_role: AccountRole;
  email_address: string;
  domain: string;
  from_name: string;
  scopes: string[];
  missing_scopes?: string[];
  needs_scope_upgrade?: boolean;
  warmup_phase: WarmupPhase;
  daily_cap: number;
  is_trial_account: boolean;
  status: string;
  gmail_history_id: string | null;
  token_expires_at: string | null;
  last_synced_at: string | null;
  sent_last_24h: number;
}

export interface SecondaryContactItem {
  email: string;
  name?: string | null;
  source?: string | null;
  confidence?: number;
}

export interface DraftQualityWarning {
  code: string;
  severity: "error" | "warning" | string;
  message: string;
}

export interface Prospect {
  id: number;
  domain: string;
  target_url: string;
  broken_url: string | null;
  canonical_key?: string | null;
  broken_http_status: number | null;
  page_title: string | null;
  page_section: string | null;
  anchor_text: string | null;
  suggested_tool_slug: string | null;
  suggested_tool_url: string | null;
  contact_email: string | null;
  contact_name: string | null;
  contact_source: string;
  contact_confidence: number;
  secondary_contacts?: SecondaryContactItem[];
  mx_valid: boolean | null;
  email_verification_status?: string | null;
  email_verification_provider?: string | null;
  email_verified_at?: string | null;
  email_is_catch_all?: boolean | null;
  email_mx_provider?: string | null;
  email_verification_detail?: string | null;
  deliverability_score?: number;
  discovery_mode?: string;
  status: string;
  notes: string | null;
  created_at: string;
}

export interface Draft {
  id: number;
  prospect_id: number;
  step_number: number;
  version: number;
  is_active: boolean;
  workspace_account_id?: number | null;
  sender_domain: string;
  template_variant?: string;
  subject: string;
  body_text: string;
  status: string;
  rejection_reason: string | null;
  approved_by: string | null;
  approved_at: string | null;
  quality_warnings?: DraftQualityWarning[];
  quality_checked_at?: string | null;
  created_by: string;
  created_at: string;
  prospect_domain?: string;
  contact_email?: string;
  contact_name?: string;
  target_url?: string;
  broken_url?: string;
  suggested_tool_url?: string;
  email_verification_status?: string | null;
  email_verified_at?: string | null;
  contact_source?: string | null;
  contact_confidence?: number;
  email_mx_provider?: string | null;
  email_is_catch_all?: boolean | null;
  deliverability_score?: number;
  discovery_mode?: string | null;
}

export interface ReplyItem {
  id: number;
  email_sent_id: number | null;
  prospect_id: number | null;
  workspace_account_id?: number | null;
  gmail_thread_id?: string | null;
  from_email: string;
  subject: string | null;
  body_text: string;
  classification: string;
  confidence: number;
  status: string;
  handled_by: string | null;
  handled_at: string | null;
  action_taken: string | null;
  received_at: string;
  prospect_domain?: string | null;
  target_url?: string | null;
  original_subject?: string | null;
}

export interface QueryItem {
  id: number;
  query_text: string;
  category: string;
  provider_hint: string | null;
  priority: number;
  enabled: boolean;
  cadence_hours: number;
  last_run_at: string | null;
  total_runs: number;
  prospects_found: number;
}

export interface SuppressionItem {
  id: number;
  entry_type: string;
  value: string;
  reason: string;
  source_ref: string | null;
  created_at: string;
}

export interface JobItem {
  id: number;
  job_type: string;
  status: string;
  priority: number;
  attempts: number;
  max_attempts: number;
  scheduled_at: string;
  claimed_by: string | null;
  started_at: string | null;
  completed_at: string | null;
  result_json: string | null;
  error_message: string | null;
  logs?: JobLogItem[];
}

export interface JobLogItem {
  id: number;
  job_id: number;
  level: string;
  message: string;
  meta_json: string | null;
  created_at: string;
}

export interface RuntimeConfig {
  version: number;
  outbound_paused: boolean;
  pause_reason: string | null;
  autonomy_tier: "tier1" | "tier2" | "tier3" | "full_autopilot";
  daily_draft_cap: number;
  max_pages_per_pr: number;
  domain_cooldown_days: number;
  max_contacts_per_domain: number;
  bounce_rate_breaker_pct: number;
  min_send_gap_seconds: number;
  max_send_gap_seconds: number;
  followup_wait_days: number;
  require_verified_to_send?: boolean;
  allow_risky_catchall?: boolean;
  allow_high_confidence_mailto_guess?: boolean;
  min_guess_deliverability_score?: number;
  allow_pattern_guess_send?: boolean;
  default_template_variant?: "default" | "value_first" | "concise_nudge" | "auto";
  quiet_hours_enabled?: boolean;
  quiet_hours_start_hour?: number;
  quiet_hours_end_hour?: number;
  auto_approve_verified_followups?: boolean;
  auto_approve_root_seo_prs?: boolean;
  browser_use_enabled?: boolean;
  browser_use_driver?: "auto" | "env_llm" | "hermes" | "human";
  browser_use_headless?: boolean;
  browser_use_otp_enabled?: boolean;
  browser_use_otp_account_label?: string | null;
  browser_use_allow_password_signup?: boolean;
  browser_use_daily_limit?: number;
  auto_execute_awesome_draft_prs?: boolean;
  auto_execute_canonical_syndication_drafts?: boolean;
  funnel_auto_discover_enabled?: boolean;
  funnel_auto_preview_enabled?: boolean;
  funnel_auto_execute_approved?: boolean;
  funnel_auto_approve_safe_directories?: boolean;
  funnel_auto_run_logged_in_only?: boolean;
  funnel_allow_public_no_login_auto?: boolean;
  shared_browser_max_bot_tabs?: number;
  shared_browser_max_human_tabs?: number;
  shared_browser_tab_idle_ttl_seconds?: number;
  shared_browser_reuse_bot_tab?: boolean;
}

export interface AuditItem {
  id: number;
  correlation_id: string;
  actor_id: string;
  actor_scope: string;
  action: string;
  entity_type: string;
  entity_id: string;
  before_json: string | null;
  after_json: string | null;
  created_at: string;
}

export interface GmailThreadSummary {
  id: string;
  from: string;
  to: string;
  subject: string;
  date: string;
  snippet: string;
  message_count: number;
  is_unread: boolean;
  labels: string[];
}

export interface GmailAttachment {
  filename: string;
  mime_type: string;
  size: number;
}

export interface GmailThreadMessage {
  id: string;
  thread_id: string;
  from: string;
  to: string;
  cc: string;
  subject: string;
  date: string;
  message_id: string;
  in_reply_to: string;
  references: string;
  snippet: string;
  body_text: string;
  body_html: string | null;
  body_truncated: boolean;
  attachments: GmailAttachment[];
  labels: string[];
  is_unread: boolean;
}

export interface GmailThreadDetail {
  id: string;
  subject: string;
  is_unread: boolean;
  messages: GmailThreadMessage[];
}

export interface SearchStatusResponse {
  providers: string[];
  google_cse: {
    enabled: boolean;
    date_pt: string;
    used: number;
    daily_limit: number;
    remaining: number;
  };
}

export interface TestSearchResultItem {
  url: string;
  title: string;
  snippet: string;
  rank: number;
  provider: string;
}

export interface TemplateAttributionRow {
  template_variant: string;
  sent: number;
  hard_bounces: number;
  replies: number;
  positive_replies: number;
  wins: number;
  reply_rate: number;
  win_rate: number;
  bounce_rate: number;
}

export interface TemplateAttributionStepRow extends TemplateAttributionRow {
  step_number: number;
}

export interface OverviewResponse {
  period_days: number;
  current: {
    drafts_created: number;
    emails_sent: number;
    hard_bounces: number;
    bounce_rate: number;
    replies_received: number;
    links_won: number;
    opt_outs: number;
  };
  template_attribution?: {
    current: {
      by_variant: TemplateAttributionRow[];
      by_variant_step: TemplateAttributionStepRow[];
    };
    window_28d: {
      by_variant: TemplateAttributionRow[];
      by_variant_step: TemplateAttributionStepRow[];
    };
  };
  pending_actions: {
    drafts_awaiting_approval: number;
    unhandled_replies: number;
    backlink_pending_approval?: number;
    backlink_needs_human?: number;
    unverified_profiles?: number;
  };
  backlink_funnels?: BacklinkStatsResponse;
  domain_summary?: {
    total_domains: number;
    domains_with_live_links: number;
    by_status: Record<string, number>;
  };
  vault_summary?: {
    total: number;
    unverified: number;
    manual_verified: number;
    live_verified: number;
    needs_attention: number;
    suspended: number;
  };
  job_counts: Record<string, number>;
  controls: {
    outbound_paused: boolean;
    pause_reason: string | null;
    autonomy_tier: string;
  };
  components: Record<string, unknown>;
  workspaces: WorkspaceAccount[];
  quotas?: Record<
    string,
    { used: number; daily_limit: number; remaining: number; date_pt: string }
  >;
  sync_savings?: {
    total_calls_saved: number;
    resources: Array<{
      resource_key: string;
      calls_saved_count: number;
      last_status: string | null;
      last_synced_at: string | null;
    }>;
  };
}

export type GoalCadence = "daily" | "weekly" | "milestone";
export type GoalType = "automated_metric" | "codebase_pr" | "bug_fix" | "outreach" | "manual";
export type GoalStatus = "active" | "achieved" | "missed" | "paused";
export type BugSource = "manual" | "github" | "gsc_anomaly" | "ga4_anomaly" | "seo_audit" | "hermes";
export type BugSeverity = "critical" | "high" | "medium" | "low";
export type BugStatus = "open" | "triaged" | "in_progress" | "pr_opened" | "resolved" | "wontfix";

export interface AnalyticsWindowMetrics {
  days: number;
  gsc_clicks: number;
  gsc_impressions: number;
  gsc_ctr: number;
  gsc_avg_position: number | null;
  gsc_max_date: string | null;
  ga4_sessions: number;
  ga4_engaged_sessions: number;
  ga4_active_users: number;
  ga4_conversions: number;
  ga4_max_date: string | null;
  indexed_pages: number | null;
}

export interface DailyMetricPoint {
  date: string;
  clicks: number;
  impressions: number;
  ctr: number;
  avg_position: number | null;
  sessions: number;
  engaged_sessions: number;
  active_users: number;
  conversions: number;
  indexed_pages: number | null;
}

export interface AnalyticsSummaryResponse {
  window_7d: AnalyticsWindowMetrics;
  window_28d: AnalyticsWindowMetrics;
  series: DailyMetricPoint[];
  catalog: {
    source?: string;
    total_routes?: number;
    indexable_routes?: number;
    indexable_pct?: number;
    error?: string;
  };
  inspected_passed_pages: number;
  synced_scopes?: {
    ga4_properties: string[];
    gsc_sites: string[];
  };
  filters?: {
    account_id: number | null;
    ga4_property_id: string | null;
    gsc_site_url: string | null;
  };
  gsc_inspect_quota: {
    used: number;
    daily_limit: number;
    remaining: number;
  };
  seo_intel: {
    provider: string;
    configured: boolean;
    daily_limit: number;
    used_today: number;
  };
  config_status: {
    ga4_configured: boolean;
    ga4_property_id?: string | null;
    bound_ga4_property_id?: string | null;
    gsc_configured: boolean;
    gsc_site_url?: string | null;
    bound_gsc_site_url?: string | null;
  };
}

export interface AnalyticsSourcesResponse {
  ga4_property_id: string | null;
  gsc_site_url: string | null;
  ga4_bindings?: WorkspaceSyncBinding[];
  gsc_bindings?: WorkspaceSyncBinding[];
  bound_account_id?: number | null;
  ops_accounts: Array<{
    id: number;
    label: string;
    email_address: string;
    account_role: AccountRole;
    status: string;
    has_analytics_scope: boolean;
    has_webmasters_scope: boolean;
  }>;
  ga4_properties: Array<{ property_id: string; display_name: string; account_name: string }>;
  gsc_sites: Array<{ site_url: string; permission_level: string }>;
  synced_scopes?: {
    ga4_properties: string[];
    gsc_sites: string[];
  };
  discovery_errors: Record<string, string>;
}

export interface WorkspaceSyncDiscoverResponse {
  account_id: number;
  calendars: Array<{ id: string; summary: string; primary: boolean }>;
  spreadsheets: Array<{ id: string; name: string; modified_time: string }>;
  errors: Record<string, string>;
}

export interface SeoPageOpportunity {
  page_url: string;
  gsc_clicks: number;
  gsc_impressions: number;
  gsc_ctr: number;
  gsc_position: number | null;
  ga4_sessions: number;
  ga4_engagement_rate: number | null;
  index_verdict: string | null;
  coverage_state: string | null;
  top_query: string | null;
  last_date: string;
  is_striking_distance: boolean;
  is_low_ctr: boolean;
  has_index_issue: boolean;
}

export interface GrowthGoal {
  id: number;
  title: string;
  description: string | null;
  cadence: GoalCadence;
  goal_type: GoalType;
  metric_key: string | null;
  target_value: number;
  current_value: number;
  unit: string;
  status: GoalStatus;
  is_recurring: boolean;
  period_start: string;
  period_end: string;
  linked_entity_type: string | null;
  linked_entity_id: number | null;
  calendar_event_id: string | null;
  auto_evaluated_at: string | null;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface BugReport {
  id: number;
  title: string;
  description: string;
  source: BugSource;
  severity: BugSeverity;
  status: BugStatus;
  affected_url: string | null;
  github_issue_number: number | null;
  github_issue_url: string | null;
  linked_pr_id: number | null;
  linked_pr_url?: string | null;
  linked_pr_number?: number | null;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface SeoPrLiftItem {
  id: number;
  codebase_pr_id: number;
  pr_number?: number | null;
  pr_url?: string | null;
  goal_id?: number | null;
  seo_audit_id?: number | null;
  page_url: string;
  opportunity_type?: string | null;
  status: string;
  merged_at: string | null;
  baseline_clicks?: number | null;
  baseline_ctr?: number | null;
  baseline_position?: number | null;
  d14_click_delta?: number | null;
  d14_ctr_delta?: number | null;
  d28_click_delta?: number | null;
  d28_ctr_delta?: number | null;
}

export interface CodebasePr {
  id: number;
  repo: string;
  pr_number: number;
  title: string;
  branch_name: string;
  status: "draft" | "open" | "merged" | "closed";
  changed_pages_count: number;
  github_url: string;
  source: "oas_updater" | "github" | "github_awesome" | "hermes";
  linked_goal_id: number | null;
  seo_lift?: SeoPrLiftItem | null;
  merged_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkspaceSyncBinding {
  id: number;
  binding_type: "calendar_goals" | "sheet_master" | "ga4_property" | "gsc_site";
  property_key?: string;
  is_primary?: boolean;
  workspace_account_id: number;
  external_id: string;
  config_json: string;
  last_synced_at: string | null;
  last_error: string | null;
  updated_at: string;
}

export interface WorkspaceSyncStatusResponse {
  bindings: WorkspaceSyncBinding[];
  env_defaults: {
    google_calendar_id: string | null;
    google_sheet_id: string | null;
  };
  ops_accounts: Array<{
    id: number;
    label: string;
    email_address: string;
    account_role: AccountRole;
    status: string;
    has_calendar_events: boolean;
    has_calendar_create?: boolean;
    has_sheets_write: boolean;
  }>;
}

export interface BacklinkJudgement {
  success?: boolean;
  failure_reason?: string | null;
  prompt_injection?: boolean;
  captcha?: boolean;
  gotchas?: string[] | string | null;
  reasoning?: string | null;
}

export interface BacklinkBrowserSessionInfo {
  target_domain: string;
  workspace_account_id: number | null;
  has_storage_state: boolean;
  has_portal_creds: boolean;
  portal_username: string | null;
  expires_at: string | null;
  expired: boolean;
  last_used_at: string | null;
}

export interface BacklinkPayloadPostContent {
  platform?: string;
  title?: string | null;
  body_markdown?: string;
  cta_url?: string | null;
  canonical_url?: string | null;
  hashtags?: string[];
  include_link_in_first_comment?: boolean;
}

export interface BacklinkActionPayloadV2 {
  schema_version?: number;
  site_type?: string;
  funnel?: string;
  objective?: string;
  entry_urls?: {
    start_url?: string;
    login_url?: string | null;
    register_url?: string | null;
    target_action_url?: string | null;
  };
  auth_plan?: {
    preferred_methods?: string[];
    google_sso_email?: string | null;
    allow_registration?: boolean;
    allow_password_signup?: boolean;
    account_identity?: {
      email?: string;
      full_name?: string;
      preferred_username?: string;
      fallback_usernames?: string[];
    };
    otp_broker?: {
      enabled?: boolean;
      mailbox?: string | null;
    };
  };
  target_asset?: {
    brand_name?: string;
    target_url?: string;
    tool_slug?: string | null;
    anchor_text?: string;
    expected_rel?: string;
    support_email?: string;
  };
  content?: {
    tagline?: string;
    short_bio?: string;
    long_description?: string;
    short_pitch?: string | null;
    categories?: string[];
    tags?: string[];
    post_content?: BacklinkPayloadPostContent | null;
  };
  milestones?: Array<Record<string, unknown>>;
  rescued_from_timeout?: boolean;
  last_stage?: string | null;
  auth_method_used?: string | null;
  username_used?: string | null;
  profile_url?: string | null;
  requires_reciprocal_link?: boolean;
  ip_block_suspected?: boolean;
  [key: string]: unknown;
}

export interface BacklinkActionItem {
  id: number;
  prospect_id: number | null;
  funnel: string;
  action_type: string;
  target_url: string;
  canonical_url_key: string;
  target_domain: string;
  status: string;
  payload: Record<string, unknown>;
  execution_log: Array<Record<string, unknown>>;
  judgement: BacklinkJudgement | null;
  screenshot_path: string | null;
  result_url: string | null;
  rel_attribute: string | null;
  needs_human_reason: string | null;
  last_paused_url?: string | null;
  otp_attempts_used?: number;
  retry_count?: number;
  domain_session?: BacklinkBrowserSessionInfo | null;
  domain_id?: number | null;
  domain_auth_state?: string;
  domain_auto_run_supported?: boolean;
  domain_blocked_reason?: string | null;
  interactive_handoff_available?: boolean;
  interactive_handoff_active?: boolean;
  steps_taken: number;
  cost_usd: number;
  approved_by: string | null;
  approved_at: string | null;
  submitted_at: string | null;
  verified_at: string | null;
  link_check_count: number;
  link_next_check_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface BacklinkFunnelSummary {
  funnel: string;
  label: string;
  phase: number;
  implemented: boolean;
  execution_mode: string;
  description: string;
  total: number;
  discovered: number;
  pending_approval: number;
  approved: number;
  needs_human_action: number;
  submitted: number;
  verified_live: number;
  rejected: number;
  failed: number;
  dofollow: number;
  nofollow: number;
  canonical: number;
  cost_usd: number;
  steps_taken: number;
  daily_limit: number | null;
  used_today: number;
  remaining_today: number | null;
}

export interface BacklinkStatsResponse {
  totals: {
    total: number;
    pending_approval: number;
    needs_human_action: number;
    submitted: number;
    verified_live: number;
    failed: number;
    dofollow: number;
    nofollow: number;
    canonical: number;
    cost_usd: number;
    steps_taken: number;
  };
  attention_count: number;
  funnels?: BacklinkFunnelSummary[];
  by_funnel?: Array<Record<string, unknown>>;
  automation?: {
    auto_discover_enabled: boolean;
    auto_preview_enabled: boolean;
    auto_execute_approved: boolean;
    auto_approve_safe_directories: boolean;
    autonomy_tier: string;
  };
  browser_quota?: {
    enabled: boolean;
    driver?: "auto" | "env_llm" | "hermes" | "human";
    unlimited?: boolean;
    available: boolean;
    agent_available?: boolean;
    llm_configured?: boolean;
    provider: string;
    model?: string;
    base_url?: string | null;
    llm_source?: string;
    llm_error?: string | null;
    hermes_mcp_ready?: boolean;
    owner_live_browser_enabled?: boolean;
    used: number;
    daily_limit: number;
    remaining: number | null;
    date_pt: string;
    interactive_handoff_available?: boolean;
    otp_enabled?: boolean;
  };
}

export interface BrandKit {
  site_name: string;
  site_url: string;
  handle?: string;
  tagline: string;
  short_description: string;
  long_description: string;
  categories: string[];
  founder_name: string;
  founder_bio?: string;
  support_email: string;
  pricing_model?: string;
  location?: string;
  github_url: string;
  twitter_url: string;
  linkedin_url?: string;
  youtube_url?: string;
  discord_url?: string;
  logo_asset: string | null;
  screenshot_assets: string[];
}

export interface SyncStateItem {
  resource_key: string;
  cooldown_seconds: number;
  last_synced_at: string | null;
  next_eligible_at: string | null;
  last_status: string;
  last_etag: string | null;
  last_payload_hash: string | null;
  last_error: string | null;
  calls_saved_count: number;
  updated_at: string;
}

export interface SyncStatusResponse {
  states: SyncStateItem[];
  total_calls_saved: number;
  cooldown_hours: {
    analytics: number;
    snapshot: number;
    github: number;
    workspace_ops: number;
    search_cache: number;
  };
  site_profile?: {
    site_name: string;
    site_domain: string;
    site_base_url: string;
    repo_path: string | null;
    site_public_dir: string;
    site_migrations_dir: string;
    github_repo: string | null;
    brand_mention_exclude_domains: string[];
    politeness_default_delay_seconds: number;
  };
}

export interface CurrentReleaseInfo {
  tag?: string;
  commit_sha?: string;
  prev_tag?: string;
  prev_sha?: string;
  deployed_at_utc?: string;
}

export interface ReleaseHistoryEntry {
  event: "deployed" | "pulled" | "rolled_back" | string;
  source?: string;
  mode?: string;
  tag?: string;
  branch?: string;
  commit_sha?: string;
  prev_tag?: string;
  prev_sha?: string;
  commits_pulled?: number;
  actor_id?: string;
  timestamp_utc: string;
}

export interface GitCommitEntry {
  sha: string;
  short_sha: string;
  message: string;
  author: string;
  timestamp: string;
}

export interface UpdateTimelineItem {
  id: string;
  kind: "pending_commit" | "release_event" | "commit";
  status: string;
  title: string;
  sha: string | null;
  short_sha: string | null;
  tag: string | null;
  author: string;
  timestamp: string;
  is_head: boolean;
}

export interface SystemUpdateStatus {
  app_version: string;
  alembic_revision: string | null;
  git_available: boolean;
  branch: string | null;
  detached: boolean;
  head_sha: string | null;
  head_short_sha: string | null;
  head_message: string | null;
  head_timestamp: string | null;
  dirty: boolean;
  dirty_files: string[];
  origin_main_sha: string | null;
  ahead_count: number;
  behind_count: number;
  current_release: CurrentReleaseInfo | null;
  release_matches_head: boolean;
  release_history: ReleaseHistoryEntry[];
  pending_commits: GitCommitEntry[];
  recent_commits: GitCommitEntry[];
  timeline: UpdateTimelineItem[];
}

export interface PullMainResult {
  already_up_to_date: boolean;
  previous_sha: string;
  new_sha: string;
  commits_pulled: number;
  changed_files_count: number;
  migrations_changed: boolean;
  deps_changed: boolean;
  frontend_changed: boolean;
  restart_recommended: boolean;
  migrations_ran: boolean;
  migrations_output: string | null;
  vps_finish_command: string | null;
  status: SystemUpdateStatus;
}

const JWT_STORAGE_KEY = "oas_session_jwt";

export function getStoredJwt(): string | null {
  return sessionStorage.getItem(JWT_STORAGE_KEY);
}

export function setStoredJwt(token: string | null): void {
  if (token) {
    sessionStorage.setItem(JWT_STORAGE_KEY, token);
  } else {
    sessionStorage.removeItem(JWT_STORAGE_KEY);
  }
}

let unauthorizedHandler: (() => void) | null = null;
let handling401 = false;

export function registerUnauthorizedHandler(cb: () => void): void {
  unauthorizedHandler = cb;
}

export class ApiError extends Error {
  status: number;
  code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getStoredJwt();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init.headers as Record<string, string> | undefined),
  };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  const resp = await fetch(`/api/v1${path}`, { ...init, headers });
  if (resp.status === 401) {
    if (!handling401) {
      handling401 = true;
      setStoredJwt(null);
      unauthorizedHandler?.();
      setTimeout(() => {
        handling401 = false;
      }, 250);
    }
    throw new ApiError("Authentication required", 401);
  }

  const text = await resp.text();
  let parsed: unknown = {};
  let jsonValid = true;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      jsonValid = false;
    }
  }
  const data =
    parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  if (!resp.ok) {
    const snippet = !jsonValid ? text.trim().slice(0, 180) : "";
    const detail =
      typeof data.detail === "string"
        ? data.detail
        : snippet || resp.statusText || `Request failed (${resp.status})`;
    const code = typeof data.code === "string" ? data.code : undefined;
    throw new ApiError(detail, resp.status, code);
  }
  if (!jsonValid) {
    throw new ApiError(
      `Invalid server response (${resp.status}): ${text.trim().slice(0, 120)}`,
      resp.status
    );
  }
  return parsed as T;
}

export const api = {
  async login(apiKey: string): Promise<{ access_token: string; role: string; scopes: string[] }> {
    const res = await request<{ access_token: string; role: string; scopes: string[] }>(
      "/auth/login",
      { method: "POST", body: JSON.stringify({ api_key: apiKey }) }
    );
    setStoredJwt(res.access_token);
    return res;
  },

  issueWsTicket: () => request<{ ticket: string; expires_in: number }>("/auth/ws-ticket", { method: "POST" }),
  getOverview: (days = 7) => request<OverviewResponse>(`/overview?period_days=${days}`),
  getWeeklyReport: () => request<{ markdown: string }>("/reports/weekly"),
  triggerSnapshot: (force = false) =>
    request<Record<string, unknown>>("/reports/snapshot", {
      method: "POST",
      body: JSON.stringify({ force }),
    }),
  getSyncStatus: () => request<SyncStatusResponse>("/system/sync-status"),
  getVerifierStatus: () => request<VerifierStatusResponse>("/system/verifier-status"),
  getSystemUpdates: (limit = 25) =>
    request<SystemUpdateStatus>(`/system/updates?limit=${limit}`),
  checkSystemUpdates: (limit = 25) =>
    request<SystemUpdateStatus>(`/system/updates/check?limit=${limit}`, { method: "POST" }),
  pullMainBranch: (run_migrations = false) =>
    request<PullMainResult>("/system/pull-main", {
      method: "POST",
      body: JSON.stringify({ run_migrations }),
    }),

  listProspects: (params: {
    status?: string;
    verification_status?: string;
    discovery_mode?: string;
    domain?: string;
    search?: string;
    limit?: number;
    offset?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params.status) sp.set("status", params.status);
    if (params.verification_status) sp.set("verification_status", params.verification_status);
    if (params.discovery_mode) sp.set("discovery_mode", params.discovery_mode);
    if (params.domain) sp.set("domain", params.domain);
    if (params.search) sp.set("search", params.search);
    if (params.limit) sp.set("limit", String(params.limit));
    if (params.offset !== undefined) sp.set("offset", String(params.offset));
    return request<{ prospects: Prospect[]; total: number }>(`/prospects?${sp.toString()}`);
  },
  verifyProspect: (id: number, force = false) =>
    request<Prospect & Record<string, unknown>>(`/prospects/${id}/verify`, {
      method: "POST",
      body: JSON.stringify({ force }),
    }),
  verifyProspectsBatch: (body: { prospect_ids?: number[]; limit?: number; force?: boolean }) =>
    request<VerifyBatchResponse>("/prospects/verify-batch", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  verifyEmailAddress: (email: string, force = false) =>
    request<EmailVerificationResult>("/prospects/verify-email", {
      method: "POST",
      body: JSON.stringify({ email, force }),
    }),
  createProspect: (body: {
    target_url: string;
    contact_email?: string | null;
    contact_name?: string | null;
    broken_url?: string | null;
    suggested_tool_url?: string | null;
    page_section?: string | null;
    anchor_text?: string | null;
    discovery_mode?: string;
  }) => request<Prospect>("/prospects", { method: "POST", body: JSON.stringify(body) }),
  updateProspect: (
    id: number,
    body: {
      contact_email?: string | null;
      contact_name?: string | null;
      contact_role?: string | null;
      suggested_tool_url?: string | null;
      status?: string | null;
      notes?: string | null;
    }
  ) => request<Prospect>(`/prospects/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  promoteProspectContact: (id: number, email: string) =>
    request<Prospect>(`/prospects/${id}/promote-contact`, {
      method: "POST",
      body: JSON.stringify({ email }),
    }),

  listDrafts: (status = "pending") => request<{ drafts: Draft[]; total: number }>(`/drafts?status=${encodeURIComponent(status)}&limit=100`),
  createDraft: (body: {
    prospect_id: number;
    step_number?: number;
    template_variant?: string;
    custom_subject?: string;
    custom_body?: string;
  }) => request<Draft>("/drafts", { method: "POST", body: JSON.stringify(body) }),
  runFollowupBatch: (body?: { limit?: number; template_variant?: string }) =>
    request<{
      candidates_checked: number;
      drafts_created: number;
      draft_ids: number[];
      skipped_suppressed: number;
      skipped_errors?: number;
      by_step?: Record<string, number>;
      by_variant?: Record<string, number>;
      reason?: string;
    }>("/drafts/followup-batch", {
      method: "POST",
      body: JSON.stringify(body ?? { limit: 25, template_variant: "auto" }),
    }),
  editDraft: (id: number, body: { subject?: string; body_text?: string }) =>
    request<Draft>(`/drafts/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  lintDraft: (id: number) =>
    request<Draft & { lint?: { blocking_errors: number; warnings: DraftQualityWarning[] } }>(
      `/drafts/${id}/lint`,
      { method: "POST" }
    ),
  approveDraft: (id: number) => request<Draft>(`/drafts/${id}/approve`, { method: "POST" }),
  rejectDraft: (id: number, reason: string) =>
    request<Draft>(`/drafts/${id}/reject`, { method: "POST", body: JSON.stringify({ reason }) }),
  sendDraftNow: (id: number, account_id?: number) =>
    request<Record<string, unknown>>(`/drafts/${id}/send`, {
      method: "POST",
      body: JSON.stringify({ account_id }),
    }),
  sendBatch: (account_label = "auto", limit = 5) =>
    request<{
      enqueued: number;
      job_ids: number[];
      mode?: string;
      account_assignments?: Record<string, number>;
      skipped_unverified?: number;
      reason?: string;
    }>("/drafts/send-batch", {
      method: "POST",
      body: JSON.stringify({ account_label, limit }),
    }),

  listReplies: (classification = "all", status = "all") =>
    request<{ replies: ReplyItem[]; total: number }>(
      `/replies?classification=${encodeURIComponent(classification)}&status=${encodeURIComponent(status)}&limit=100`
    ),
  handleReply: (id: number, action: ReplyAction, notes?: string) =>
    request<ReplyItem>(`/replies/${id}/handle`, {
      method: "POST",
      body: JSON.stringify({ action, notes }),
    }),

  listQueries: () => request<{ queries: QueryItem[] }>("/queries"),
  getKeywordStatus: () => request<KeywordStatusResponse>("/keywords/status"),
  researchKeywords: (body: {
    seed_keywords?: string[];
    page_url?: string | null;
    include_serp?: boolean;
    limit?: number;
  }) =>
    request<KeywordResearchResponse>("/keywords/research", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  indexUrlsNow: (body: { urls: string[]; request_indexing?: boolean; inspect_first?: boolean }) =>
    request<IndexNowResponse>("/keywords/index-now", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  queueKeywordsForAgent: (body: {
    keywords: KeywordIdeaItem[];
    delegate_to_agent?: "sage" | "scout" | null;
  }) =>
    request<{ published: boolean; context_id: number; count: number; delegated_task?: unknown }>(
      "/keywords/queue-agent",
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),
  createQuery: (body: { query_text: string; category?: string; priority?: number }) =>
    request<QueryItem>("/queries", { method: "POST", body: JSON.stringify(body) }),
  updateQuery: (id: number, body: Partial<QueryItem>) =>
    request<QueryItem>(`/queries/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteQuery: (id: number) => request<{ deleted: boolean }>(`/queries/${id}`, { method: "DELETE" }),
  runQueryNow: (id: number) => request<{ job: JobItem }>(`/queries/${id}/run`, { method: "POST" }),
  getSearchStatus: () => request<SearchStatusResponse>("/queries/search-status"),
  runTestSearch: (body: {
    query: string;
    limit?: number;
    provider_hint?: string | null;
    bypass_cache?: boolean;
  }) =>
    request<{
      query: string;
      provider_used: string | null;
      cached?: boolean;
      results: TestSearchResultItem[];
      status: SearchStatusResponse;
    }>("/queries/test-search", { method: "POST", body: JSON.stringify(body) }),
  runDiscoveryMode: (body: {
    mode: string;
    target?: string | null;
    limit?: number;
    persist?: boolean;
  }) =>
    request<Record<string, unknown>>("/queries/discover-mode", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  listSuppression: () => request<{ entries: SuppressionItem[]; total: number }>("/suppression?limit=200"),
  checkSuppression: (value: string) =>
    request<{ query: string; chain: string[]; suppressed: boolean; matches: string[] }>(
      `/suppression/check?value=${encodeURIComponent(value)}`
    ),
  addSuppression: (value: string, reason = "manual") =>
    request<{ entry: SuppressionItem; created: boolean }>("/suppression", {
      method: "POST",
      body: JSON.stringify({ value, reason }),
    }),
  deleteSuppression: (id: number) => request<{ deleted: boolean }>(`/suppression/${id}`, { method: "DELETE" }),

  listJobs: (status = "all") => request<{ jobs: JobItem[]; total: number }>(`/jobs?status=${encodeURIComponent(status)}&limit=100`),
  getJobDetail: (id: number) => request<JobItem>(`/jobs/${id}`),
  retryJob: (id: number) => request<JobItem>(`/jobs/${id}/retry`, { method: "POST" }),
  cancelJob: (id: number) => request<JobItem>(`/jobs/${id}/cancel`, { method: "POST" }),
  reconcileJobs: (body?: { dry_run?: boolean; include_all_failed_jobs?: boolean; acknowledge_tasks?: boolean }) =>
    request<{
      dry_run: boolean;
      reconciled_jobs: Array<{ job_id: number; job_type: string; previous_status: string; reason: string }>;
      cancelled_job_ids: number[];
      reconciled_draft_ids: number[];
      reconciled_backlink_ids: number[];
      added_cooldown_funnels: string[];
      acknowledged_task_ids: number[];
      closed_cycle_ids: number[];
      summary: {
        jobs_cleared: number;
        drafts_reconciled: number;
        backlinks_reconciled: number;
        tasks_acknowledged: number;
        cycles_closed: number;
      };
    }>("/jobs/reconcile", { method: "POST", body: JSON.stringify(body ?? {}) }),

  listWorkspaces: () => request<{ workspaces: WorkspaceAccount[] }>("/workspaces"),
  createOAuthWorkspace: (body: {
    label: string;
    email_address: string;
    from_name: string;
    account_role: AccountRole;
    is_trial_account: boolean;
  }) => request<WorkspaceAccount>("/workspaces", { method: "POST", body: JSON.stringify(body) }),
  updateWorkspace: (id: number, body: Partial<Pick<WorkspaceAccount, "warmup_phase" | "daily_cap" | "status" | "account_role">>) =>
    request<WorkspaceAccount>(`/workspaces/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteWorkspace: (id: number) =>
    request<{
      deleted: boolean;
      id: number;
      label: string;
      email_address: string;
      google_revoked?: boolean;
    }>(`/workspaces/${id}`, { method: "DELETE" }),
  sweepWorkspaceTokenHealth: (refresh_window_minutes = 30) =>
    request<{
      checked: number;
      healthy_count: number;
      refreshed_count: number;
      needs_reauth_count: number;
      failed_count: number;
      skipped_count: number;
    }>("/workspaces/health-sweep", {
      method: "POST",
      body: JSON.stringify({ refresh_window_minutes }),
    }),
  getOAuthAuthorizeUrl: (id: number) =>
    request<{ authorize_url: string }>(`/workspaces/${id}/oauth/authorize-url`, { method: "POST" }),
  testWorkspace: (id: number) =>
    request<{ ok: boolean; email_address?: string; history_id?: string }>(`/workspaces/${id}/test`, { method: "POST" }),
  syncWorkspace: (id: number) =>
    request<{ processed: number; auto_suppressed: number; bounces: number }>(`/workspaces/${id}/sync`, { method: "POST" }),
  listWorkspaceThreads: (
    id: number,
    params: {
      folder?: "inbox" | "sent" | "all";
      q?: string;
      limit?: number;
      page_token?: string | null;
      refresh?: boolean;
    }
  ) => {
    const sp = new URLSearchParams();
    if (params.folder) sp.set("folder", params.folder);
    if (params.q) sp.set("q", params.q);
    if (params.limit) sp.set("limit", String(params.limit));
    if (params.page_token) sp.set("page_token", params.page_token);
    if (params.refresh) sp.set("refresh", "true");
    return request<{
      threads: GmailThreadSummary[];
      next_page_token: string | null;
      result_size_estimate: number;
      cached?: boolean;
    }>(`/workspaces/${id}/threads?${sp.toString()}`);
  },
  getWorkspaceThread: (id: number, threadId: string) =>
    request<GmailThreadDetail>(`/workspaces/${id}/threads/${encodeURIComponent(threadId)}`),
  markWorkspaceThreadRead: (id: number, threadId: string, unread: boolean) =>
    request<{ id: string; unread: boolean }>(
      `/workspaces/${id}/threads/${encodeURIComponent(threadId)}/read`,
      { method: "POST", body: JSON.stringify({ unread }) }
    ),
  sendManualEmail: (
    id: number,
    body: {
      to_email: string;
      subject: string;
      body_text: string;
      gmail_thread_id?: string | null;
      in_reply_to?: string | null;
      references?: string | null;
      include_unsubscribe?: boolean;
      override_warmup?: boolean;
      idempotency_key?: string | null;
    }
  ) =>
    request<Record<string, unknown>>(`/workspaces/${id}/messages/send`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getConfig: () => request<RuntimeConfig>("/config"),
  updateConfig: (body: Partial<RuntimeConfig>) =>
    request<RuntimeConfig>("/config", { method: "PATCH", body: JSON.stringify(body) }),
  pauseOutbound: (reason = "Paused by owner") =>
    request<RuntimeConfig>("/control/pause", { method: "POST", body: JSON.stringify({ reason }) }),
  resumeOutbound: () => request<RuntimeConfig>("/control/resume", { method: "POST" }),

  listAudit: (actor_scope?: string) => {
    const q = actor_scope ? `?actor_scope=${encodeURIComponent(actor_scope)}&limit=50` : "?limit=100";
    return request<{ items: AuditItem[]; total: number }>(`/audit${q}`);
  },

  // Growth OS: Analytics & SEO
  getAnalyticsSummary: (params: {
    days?: number;
    account_id?: number;
    ga4_property_id?: string;
    gsc_site_url?: string;
  } = {}) => {
    const sp = new URLSearchParams();
    sp.set("days", String(params.days ?? 28));
    if (params.account_id) sp.set("account_id", String(params.account_id));
    if (params.ga4_property_id) sp.set("ga4_property_id", params.ga4_property_id);
    if (params.gsc_site_url) sp.set("gsc_site_url", params.gsc_site_url);
    return request<AnalyticsSummaryResponse>(`/analytics/summary?${sp.toString()}`);
  },
  listAnalyticsPages: (params: {
    filter?: "all" | "striking_distance" | "low_ctr" | "index_issues";
    min_impressions?: number;
    max_ctr?: number;
    pos_min?: number;
    pos_max?: number;
    account_id?: number;
    ga4_property_id?: string;
    gsc_site_url?: string;
    limit?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params.filter) sp.set("filter", params.filter);
    if (params.min_impressions !== undefined) sp.set("min_impressions", String(params.min_impressions));
    if (params.max_ctr !== undefined) sp.set("max_ctr", String(params.max_ctr));
    if (params.pos_min !== undefined) sp.set("pos_min", String(params.pos_min));
    if (params.pos_max !== undefined) sp.set("pos_max", String(params.pos_max));
    if (params.account_id) sp.set("account_id", String(params.account_id));
    if (params.ga4_property_id) sp.set("ga4_property_id", params.ga4_property_id);
    if (params.gsc_site_url) sp.set("gsc_site_url", params.gsc_site_url);
    if (params.limit !== undefined) sp.set("limit", String(params.limit));
    return request<{ pages: SeoPageOpportunity[]; total: number }>(`/analytics/pages?${sp.toString()}`);
  },
  syncAnalytics: (body: {
    account_id?: number;
    ga4_property_id?: string | null;
    gsc_site_url?: string | null;
    sync_all_in_account?: boolean;
    days_back?: number;
    inspect_limit?: number;
    force?: boolean;
  } = {}) =>
    request<Record<string, unknown>>("/analytics/sync", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getAnalyticsSources: (params: { account_id?: number; discover?: boolean; refresh?: boolean } = {}) => {
    const sp = new URLSearchParams();
    if (params.account_id) sp.set("account_id", String(params.account_id));
    if (params.discover) sp.set("discover", "true");
    if (params.refresh) sp.set("refresh", "true");
    return request<AnalyticsSourcesResponse>(`/analytics/sources?${sp.toString()}`);
  },
  saveAnalyticsSources: (body: {
    workspace_account_id: number;
    ga4_property_id?: string | null;
    gsc_site_url?: string | null;
    property_key?: string | null;
    is_primary?: boolean;
  }) =>
    request<AnalyticsSourcesResponse>("/analytics/sources", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  listPrLift: (params: { status?: string; limit?: number; offset?: number } = {}) => {
    const sp = new URLSearchParams();
    if (params.status) sp.set("status", params.status);
    if (params.limit !== undefined) sp.set("limit", String(params.limit));
    if (params.offset !== undefined) sp.set("offset", String(params.offset));
    return request<{ items: SeoPrLiftItem[]; total: number }>(`/analytics/pr-lift?${sp.toString()}`);
  },
  evaluatePrLift: () =>
    request<{
      max_gsc_date?: string | null;
      baselines_captured: number;
      d14_evaluated: number;
      d28_evaluated: number;
    }>("/analytics/pr-lift/evaluate", { method: "POST" }),

  // Growth OS: Goals
  listGoals: (params: { cadence?: string; status?: string; limit?: number } = {}) => {
    const sp = new URLSearchParams();
    if (params.cadence) sp.set("cadence", params.cadence);
    if (params.status) sp.set("status", params.status);
    if (params.limit) sp.set("limit", String(params.limit));
    return request<{ goals: GrowthGoal[]; total: number }>(`/goals?${sp.toString()}`);
  },
  createGoal: (body: {
    title: string;
    description?: string | null;
    cadence: GoalCadence;
    goal_type: GoalType;
    metric_key?: string | null;
    target_value: number;
    unit?: string;
    is_recurring?: boolean;
    period_start?: string | null;
    period_end?: string | null;
  }) => request<GrowthGoal>("/goals", { method: "POST", body: JSON.stringify(body) }),
  updateGoal: (
    id: number,
    body: Partial<Pick<GrowthGoal, "title" | "description" | "target_value" | "current_value" | "status" | "is_recurring">>
  ) => request<GrowthGoal>(`/goals/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteGoal: (id: number) => request<{ deleted: boolean }>(`/goals/${id}`, { method: "DELETE" }),
  evaluateGoals: (sync_workspace = false) =>
    request<Record<string, unknown>>("/goals/evaluate", {
      method: "POST",
      body: JSON.stringify({ sync_workspace }),
    }),

  // Growth OS: Bugs & PRs
  listBugs: (params: { source?: string; severity?: string; status?: string } = {}) => {
    const sp = new URLSearchParams();
    if (params.source) sp.set("source", params.source);
    if (params.severity) sp.set("severity", params.severity);
    if (params.status) sp.set("status", params.status);
    return request<{ bugs: BugReport[]; total: number }>(`/bugs?${sp.toString()}`);
  },
  createBug: (body: {
    title: string;
    description: string;
    severity?: BugSeverity;
    source?: BugSource;
    affected_url?: string | null;
    push_to_github?: boolean;
  }) => request<BugReport>("/bugs", { method: "POST", body: JSON.stringify(body) }),
  updateBug: (
    id: number,
    body: Partial<Pick<BugReport, "status" | "severity" | "title" | "description" | "linked_pr_id">>
  ) => request<BugReport>(`/bugs/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  pushBugToGithub: (
    id: number,
    body?: { autofix_label?: boolean; labels?: string[] }
  ) =>
    request<BugReport>(`/bugs/${id}/push-github`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  pushOpenBugsToGithub: (body?: {
    bug_ids?: number[];
    autofix_label?: boolean;
    limit?: number;
  }) =>
    request<{ pushed: BugReport[]; count: number; skipped_ids: number[] }>(
      "/bugs/push-github-batch",
      {
        method: "POST",
        body: JSON.stringify(body ?? {}),
      }
    ),
  triggerBugAutofix: (
    id: number,
    body?: { workflow_id?: string; ref?: string }
  ) =>
    request<{
      mode: "issue_labeled" | "workflow_dispatch";
      workflow: string;
      ref: string;
      issue_number: number;
      bug: BugReport;
    }>(`/bugs/${id}/trigger-autofix`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  linkBugToGoal: (id: number, cadence: GoalCadence = "weekly") =>
    request<GrowthGoal>(`/bugs/${id}/link-goal`, {
      method: "POST",
      body: JSON.stringify({ cadence }),
    }),
  listPrs: (params: { status?: string; source?: string } = {}) => {
    const sp = new URLSearchParams();
    if (params.status) sp.set("status", params.status);
    if (params.source) sp.set("source", params.source);
    return request<{ prs: CodebasePr[]; total: number }>(`/prs?${sp.toString()}`);
  },
  syncGithub: (force = false) =>
    request<Record<string, unknown>>("/prs/sync-github", {
      method: "POST",
      body: JSON.stringify({ force }),
    }),

  // Growth OS: Workspace Sync (Calendar & Master Sheet)
  getWorkspaceSyncStatus: () => request<WorkspaceSyncStatusResponse>("/workspaces/sync/status"),
  discoverWorkspaceSyncResources: (account_id?: number) => {
    const q = account_id ? `?account_id=${account_id}` : "";
    return request<WorkspaceSyncDiscoverResponse>(`/workspaces/sync/discover${q}`);
  },
  upsertWorkspaceSyncBinding: (body: {
    binding_type: "calendar_goals" | "sheet_master" | "ga4_property" | "gsc_site";
    workspace_account_id: number;
    external_id: string;
    property_key?: string | null;
    is_primary?: boolean;
  }) =>
    request<WorkspaceSyncBinding>("/workspaces/sync/bindings", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  deleteWorkspaceSyncBinding: (bindingId: number) =>
    request<{ deleted: boolean; id: number }>(`/workspaces/sync/bindings/${bindingId}`, {
      method: "DELETE",
    }),
  reconcileGoalsFromSheet: (body: { property_key?: string | null; account_id?: number } = {}) =>
    request<{
      skipped?: boolean;
      reason?: string;
      tab?: string;
      reconciled: Array<Record<string, unknown>>;
      conflicts: Array<Record<string, unknown>>;
      skipped_finalized: number;
    }>("/workspaces/sync/reconcile-goals", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  runWorkspaceSync: (
    body: {
      calendar?: boolean;
      sheets?: boolean;
      reconcile_goals?: boolean;
      property_key?: string | null;
      account_id?: number;
      force?: boolean;
    } = {}
  ) =>
    request<Record<string, unknown>>("/workspaces/sync/run", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  createWorkspaceCalendar: (
    body: { summary?: string; time_zone?: string; account_id?: number; bind?: boolean } = {}
  ) =>
    request<{
      account_id: number;
      calendar: { id: string; summary: string; time_zone: string };
      binding: WorkspaceSyncBinding | null;
    }>("/workspaces/sync/create-calendar", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  createWorkspaceSheet: (
    body: {
      title?: string;
      account_id?: number;
      bind?: boolean;
      sync_immediately?: boolean;
    } = {}
  ) =>
    request<{
      account_id: number;
      spreadsheet: { id: string; name: string; url: string; tabs: string[] };
      binding: WorkspaceSyncBinding | null;
      sync: Record<string, unknown> | null;
    }>("/workspaces/sync/create-sheet", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // claude-seo v2.5.0: SEO & 5-Pillar GEO Studio
  listSeoAudits: (
    params: {
      audit_type?: string;
      min_overall?: number;
      max_overall?: number;
      has_critical?: boolean;
      q?: string;
      limit?: number;
      offset?: number;
    } = {}
  ) => {
    const sp = new URLSearchParams();
    if (params.audit_type) sp.set("audit_type", params.audit_type);
    if (params.min_overall !== undefined) sp.set("min_overall", String(params.min_overall));
    if (params.max_overall !== undefined) sp.set("max_overall", String(params.max_overall));
    if (params.has_critical !== undefined) sp.set("has_critical", String(params.has_critical));
    if (params.q) sp.set("q", params.q);
    if (params.limit) sp.set("limit", String(params.limit));
    if (params.offset !== undefined) sp.set("offset", String(params.offset));
    return request<{ items: SeoAuditItem[]; summary: SeoAuditSummary }>(`/seo-audits?${sp.toString()}`);
  },
  getSeoAuditDetail: (id: number) => request<SeoAuditItem>(`/seo-audits/${id}`),
  runSeoAudit: (body: {
    url?: string;
    urls?: string[];
    limit?: number;
    force?: boolean;
    check_internal_links?: boolean;
    check_spa?: boolean;
    fetch_cwv?: boolean;
  }) =>
    request<{
      audit?: SeoAuditItem;
      audited_count?: number;
      cached_count?: number;
      audits?: SeoAuditItem[];
      errors?: { url: string; error: string }[];
    }>("/seo-audits/run", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  runSitemapParityAudit: (
    body: { origin?: string; probe_limit?: number; force?: boolean } = {}
  ) =>
    request<{ audit?: SeoAuditItem }>("/seo-audits/sitemap-parity", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  proposeSeoFixPr: (
    auditId: number,
    body: {
      patch_operations?: Record<string, unknown>[];
      create_root_ai_files?: boolean;
      branch_name?: string;
      dry_run?: boolean;
    } = {}
  ) =>
    request<SeoProposePrResponse>(`/seo-audits/${auditId}/propose-pr`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // Target Site Catalog (toolbox24.org)
  getCatalogSummary: () => request<CatalogSummaryResponse>("/catalog/summary"),
  listCatalogRoutes: (
    params: {
      q?: string;
      route_type?: string;
      category?: string;
      is_indexable?: boolean;
      limit?: number;
      offset?: number;
    } = {}
  ) => {
    const sp = new URLSearchParams();
    if (params.q) sp.set("q", params.q);
    if (params.route_type) sp.set("route_type", params.route_type);
    if (params.category) sp.set("category", params.category);
    if (params.is_indexable !== undefined) sp.set("is_indexable", String(params.is_indexable));
    if (params.limit !== undefined) sp.set("limit", String(params.limit));
    if (params.offset !== undefined) sp.set("offset", String(params.offset));
    return request<CatalogRoutesResponse>(`/catalog/routes?${sp.toString()}`);
  },
  testCatalogMatch: (body: {
    anchor_text?: string | null;
    page_section?: string | null;
    broken_url?: string | null;
    limit?: number;
  }) =>
    request<CatalogMatchResponse>("/catalog/match", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  syncLiveCatalog: (include_currency_pairs = true) =>
    request<CatalogSyncResponse>("/catalog/sync", {
      method: "POST",
      body: JSON.stringify({ include_currency_pairs }),
    }),

  sendProspectToContactForm: (prospectId: number) =>
    request<{ action: BacklinkActionItem; created: boolean }>(
      `/prospects/${prospectId}/to-contact-form`,
      { method: "POST" }
    ),

  getBacklinksStats: () => request<BacklinkStatsResponse>("/backlinks/stats"),
  listBacklinkActions: (params: {
    funnel?: string;
    status?: string;
    action_type?: string;
    rel_attribute?: string;
    search?: string;
    limit?: number;
    offset?: number;
  } = {}) => {
    const sp = new URLSearchParams();
    if (params.funnel) sp.set("funnel", params.funnel);
    if (params.status) sp.set("status", params.status);
    if (params.action_type) sp.set("action_type", params.action_type);
    if (params.rel_attribute) sp.set("rel_attribute", params.rel_attribute);
    if (params.search) sp.set("search", params.search);
    if (params.limit !== undefined) sp.set("limit", String(params.limit));
    if (params.offset !== undefined) sp.set("offset", String(params.offset));
    return request<{ actions: BacklinkActionItem[]; total: number }>(
      `/backlinks/actions?${sp.toString()}`
    );
  },
  discoverBacklinkFunnel: (body: {
    funnel: string;
    seed_topic: string;
    limit?: number;
    tool_slug?: string;
    discovery_source?: "auto" | "search" | "browser_use";
  }) =>
    request<{
      funnel: string;
      phase: number;
      implemented: boolean;
      created: number;
      deduplicated: number;
      tool_slug?: string;
      discovery_source?: string;
      actions: BacklinkActionItem[];
      message?: string;
    }>("/backlinks/discover", { method: "POST", body: JSON.stringify(body) }),
  previewBacklinkAction: (id: number) =>
    request<BacklinkActionItem>(`/backlinks/actions/${id}/preview`, { method: "POST" }),
  getBacklinkAction: (id: number) =>
    request<BacklinkActionItem>(`/backlinks/actions/${id}`),
  executeBacklinkAction: (id: number) =>
    request<Record<string, unknown>>(`/backlinks/actions/${id}/execute`, { method: "POST" }),
  startBacklinkHandoffBrowser: (id: number) =>
    request<{ action_id: number; started: boolean; already_active: boolean; target_url: string }>(
      `/backlinks/actions/${id}/handoff-browser`,
      { method: "POST" }
    ),
  completeBacklinkHandoffBrowser: (id: number, autoResume = true) =>
    request<{ action: BacklinkActionItem; job: Record<string, unknown> | null }>(
      `/backlinks/actions/${id}/handoff-complete`,
      { method: "POST", body: JSON.stringify({ auto_resume: autoResume }) }
    ),
  resumeBacklinkAction: (id: number, enqueueExecution = false) =>
    request<{ action: BacklinkActionItem; job: Record<string, unknown> | null }>(
      `/backlinks/actions/${id}/resume`,
      { method: "POST", body: JSON.stringify({ enqueue_execution: enqueueExecution }) }
    ),
  revealBacklinkCredentials: (id: number) =>
    request<{ target_domain: string; username: string; password: string }>(
      `/backlinks/actions/${id}/credentials`
    ),
  clearBacklinkSession: (domain: string) =>
    request<{ target_domain: string; deleted: number }>(
      `/backlinks/sessions/${encodeURIComponent(domain)}`,
      { method: "DELETE" }
    ),
  retryFailedBacklinkActions: (body?: {
    action_ids?: number[];
    funnel?: string;
    include_approved?: boolean;
    execute_now?: boolean;
  }) =>
    request<{
      retried_count: number;
      executed_count: number;
      retried_ids: number[];
      errors: Array<{ action_id: number; error: string }>;
    }>("/backlinks/retry-failed", { method: "POST", body: JSON.stringify(body ?? {}) }),
  runBacklinkAutomation: (body?: {
    funnels?: string[];
    seed_topic?: string;
    tool_slug?: string;
    limit_per_funnel?: number;
    discovery_source?: "auto" | "search" | "browser_use";
    preview_new?: boolean;
    approve_eligible?: boolean;
    execute_approved?: boolean;
    retry_failed?: boolean;
  }) =>
    request<{
      funnels: string[];
      discovered_created: number;
      deduplicated: number;
      previewed: number;
      approved: number;
      executed: number;
      retried?: { retried_count: number; executed_count: number } | null;
      funnel_breakdown: Array<Record<string, unknown>>;
      errors: Array<Record<string, unknown>>;
    }>("/backlinks/automate", { method: "POST", body: JSON.stringify(body ?? {}) }),
  browseFreeBacklinks: (body: {
    queries?: string[];
    seed_urls?: string[];
    target_url?: string;
    task_prompt?: string;
    limit?: number;
  }) =>
    request<Record<string, unknown>>("/backlinks/browse", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  approveBacklinkAction: (
    id: number,
    body?: { payload?: Record<string, unknown>; enqueue_execution?: boolean }
  ) =>
    request<{ action: BacklinkActionItem; job: Record<string, unknown> | null }>(
      `/backlinks/actions/${id}/approve`,
      { method: "POST", body: JSON.stringify(body ?? {}) }
    ),
  updateBacklinkActionPayload: (id: number, payload: Record<string, unknown>) =>
    request<BacklinkActionItem>(`/backlinks/actions/${id}/payload`, {
      method: "PATCH",
      body: JSON.stringify({ payload }),
    }),
  refreshBacklinkActionPayload: (
    id: number,
    body?: {
      regenerate?: boolean;
      site_type?: string | null;
      post_content?: Record<string, unknown> | null;
    }
  ) =>
    request<BacklinkActionItem>(`/backlinks/actions/${id}/refresh-payload`, {
      method: "POST",
      body: JSON.stringify(body ?? { regenerate: true }),
    }),
  refreshOldBacklinkPayloads: (body?: {
    action_ids?: number[];
    funnel?: string;
    only_legacy_v1?: boolean;
    regenerate?: boolean;
    limit?: number;
  }) =>
    request<{
      updated_count: number;
      skipped_count: number;
      updated_ids: number[];
      actions: BacklinkActionItem[];
      errors: Array<{ action_id: number; error: string }>;
    }>("/backlinks/actions/refresh-payloads", {
      method: "POST",
      body: JSON.stringify(body ?? { only_legacy_v1: false, regenerate: false }),
    }),
  startOverBacklinkAction: (
    id: number,
    body?: {
      target_status?: "pending_approval" | "approved";
      regenerate_payload?: boolean;
      clear_domain_session?: boolean;
      enqueue_execution?: boolean;
      site_type?: string | null;
    }
  ) =>
    request<{
      action: BacklinkActionItem;
      previous_status: string;
      target_status: string;
      cleared_domain_session: boolean;
      job: Record<string, unknown> | null;
    }>(`/backlinks/actions/${id}/start-over`, {
      method: "POST",
      body: JSON.stringify(
        body ?? { target_status: "pending_approval", regenerate_payload: true }
      ),
    }),
  rejectBacklinkAction: (id: number, reason?: string) =>
    request<BacklinkActionItem>(`/backlinks/actions/${id}/reject`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  completeManualBacklinkAction: (
    id: number,
    body: { result_url?: string; rel_attribute?: string; notes?: string }
  ) =>
    request<{ action: BacklinkActionItem; scheduled_verify_jobs: number }>(
      `/backlinks/actions/${id}/complete-manual`,
      { method: "POST", body: JSON.stringify(body) }
    ),
  verifyBacklinkAction: (id: number) =>
    request<Record<string, unknown>>(`/backlinks/actions/${id}/verify`, { method: "POST" }),
  bulkBacklinkActions: (body: {
    action_ids: number[];
    operation: "approve" | "reject" | "verify" | "retry";
    reason?: string;
  }) =>
    request<{ processed: number; failed: number }>("/backlinks/actions/bulk", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  async fetchBacklinkScreenshotBlobUrl(actionId: number): Promise<string> {
    const token = getStoredJwt();
    const headers: Record<string, string> = {};
    if (token) headers.Authorization = `Bearer ${token}`;
    const resp = await fetch(`/api/v1/backlinks/actions/${actionId}/screenshot`, { headers });
    if (!resp.ok) {
      throw new ApiError("Failed to fetch screenshot", resp.status);
    }
    const blob = await resp.blob();
    return URL.createObjectURL(blob);
  },
  getBrandKit: () => request<BrandKit>("/backlinks/brand-kit"),
  updateBrandKit: (body: Partial<BrandKit>) =>
    request<BrandKit>("/backlinks/brand-kit", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  async uploadBrandKitAsset(
    kind: "logo" | "screenshot",
    file: File
  ): Promise<{ filename: string; kind: string; brand_kit: BrandKit }> {
    const token = getStoredJwt();
    const headers: Record<string, string> = {};
    if (token) headers.Authorization = `Bearer ${token}`;
    const fd = new FormData();
    fd.append("file", file);
    const resp = await fetch(`/api/v1/backlinks/brand-kit/assets?kind=${kind}`, {
      method: "POST",
      headers,
      body: fd,
    });
    if (!resp.ok) {
      const text = await resp.text();
      let msg = resp.statusText;
      try {
        const parsed = JSON.parse(text) as { detail?: string };
        if (parsed.detail) msg = parsed.detail;
      } catch {
        // ignore
      }
      throw new ApiError(msg, resp.status);
    }
    return (await resp.json()) as { filename: string; kind: string; brand_kit: BrandKit };
  },
  async fetchBrandKitAssetBlobUrl(filename: string): Promise<string> {
    const token = getStoredJwt();
    const headers: Record<string, string> = {};
    if (token) headers.Authorization = `Bearer ${token}`;
    const resp = await fetch(
      `/api/v1/backlinks/brand-kit/assets/${encodeURIComponent(filename)}`,
      { headers }
    );
    if (!resp.ok) {
      throw new ApiError("Failed to load brand asset", resp.status);
    }
    const blob = await resp.blob();
    return URL.createObjectURL(blob);
  },

  // Shared Persistent Live Browser & Residential/Mobile Proxy Relay
  getBrowserStatus: () => request<SharedBrowserStatus>("/browser/status"),
  getBrowserContext: (url?: string, tabId?: string) => {
    const params = new URLSearchParams();
    if (url) params.set("url", url);
    if (tabId) params.set("tab_id", tabId);
    const q = params.toString() ? `?${params.toString()}` : "";
    return request<SharedBrowserContext>(`/browser/context${q}`);
  },
  takeBrowserControl: (body?: { url?: string; action_id?: number; tab_id?: string }) =>
    request<SharedBrowserStatus>("/browser/take-control", {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  loadHumanBrowserQueue: (body?: {
    statuses?: string[];
    action_ids?: number[];
    limit?: number;
  }) =>
    request<{
      loaded_count: number;
      tabs: SharedBrowserTabBinding[];
      status: SharedBrowserStatus;
    }>("/browser/load-human-queue", {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  completeBrowserTabHandoff: (
    tabId: string,
    body?: {
      action_id?: number;
      save_domain_session?: boolean;
      enqueue_execution?: boolean;
      auto_advance?: boolean;
      release_if_queue_empty?: boolean;
    }
  ) =>
    request<{
      action: BacklinkActionItem;
      job: Record<string, unknown> | null;
      next_tab_id: string | null;
      remaining_count: number;
      status: SharedBrowserStatus;
    }>(`/browser/tabs/${encodeURIComponent(tabId)}/complete-handoff`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  releaseBrowserControl: (body?: { save_domain_session?: boolean; handoff_action_id?: number }) =>
    request<SharedBrowserStatus & { handoff_job?: Record<string, unknown> | null }>(
      "/browser/release",
      { method: "POST", body: JSON.stringify(body ?? {}) }
    ),
  navigateBrowser: (body: {
    action: "goto" | "back" | "forward" | "reload" | "new_tab" | "activate_tab" | "close_tab";
    url?: string;
    tab_id?: string;
  }) =>
    request<{ navigation: Record<string, unknown>; status: SharedBrowserStatus }>(
      "/browser/navigate",
      { method: "POST", body: JSON.stringify(body) }
    ),
  saveBrowserLoginToVault: (body: {
    platform_name?: string;
    login_email?: string;
    profile_url?: string;
    username?: string;
    password?: string;
    domain?: string;
  }) =>
    request<Record<string, unknown>>("/browser/save-to-vault", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  pruneBrowserTabs: () =>
    request<{ reconciled: Record<string, unknown>; status: SharedBrowserStatus }>(
      "/browser/tabs/prune",
      { method: "POST" }
    ),
  getBrowserProxy: () => request<BrowserProxyConfig>("/browser/proxy"),
  updateBrowserProxy: (body: {
    enabled: boolean;
    fail_closed: boolean;
    label?: string;
    protocol: "http" | "https" | "socks5" | "socks5h";
    host: string;
    port: number;
    username?: string | null;
    password?: string | null;
    clear_credentials?: boolean;
    bypass_hosts?: string[];
  }) =>
    request<BrowserProxyConfig>("/browser/proxy", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  testBrowserProxy: (body?: {
    enabled?: boolean;
    fail_closed?: boolean;
    label?: string;
    protocol?: "http" | "https" | "socks5" | "socks5h";
    host?: string;
    port?: number;
    username?: string | null;
    password?: string | null;
    clear_credentials?: boolean;
  }) =>
    request<BrowserProxyTestResult>("/browser/proxy/test", {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),

  // Domain-Centric Prospects & Domain 360 Hub
  listDomains: (params?: {
    status?: string;
    site_type?: string;
    auth_state?: string;
    auto_run_supported?: boolean;
    include_blocked?: boolean;
    search?: string;
    preset?: string;
    limit?: number;
    offset?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params?.status) sp.set("status", params.status);
    if (params?.site_type) sp.set("site_type", params.site_type);
    if (params?.auth_state) sp.set("auth_state", params.auth_state);
    if (params?.auto_run_supported !== undefined) {
      sp.set("auto_run_supported", String(params.auto_run_supported));
    }
    if (params?.include_blocked) sp.set("include_blocked", "true");
    if (params?.search) sp.set("search", params.search);
    if (params?.preset) sp.set("preset", params.preset);
    if (params?.limit) sp.set("limit", String(params.limit));
    if (params?.offset) sp.set("offset", String(params.offset));
    const q = sp.toString();
    return request<ListDomainsResponse>(`/domains${q ? `?${q}` : ""}`);
  },
  resolveProspectDomain: (prospectId: number) =>
    request<{ prospect_id: number; target_domain_id: number; domain: string }>(
      `/prospects/${prospectId}/domain`
    ),
  createDomain: (body: {
    domain: string;
    display_name?: string;
    site_type?: string;
    priority_score?: number;
    tags?: string[];
    notes?: string;
  }) =>
    request<TargetDomainItem>("/domains", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getDomain360: (domainId: number) => request<Domain360Response>(`/domains/${domainId}`),
  updateDomain: (
    domainId: number,
    body: {
      display_name?: string | null;
      site_type?: string;
      status?: string;
      priority_score?: number;
      tags?: string[];
      notes?: string | null;
      reminder_at?: string | null;
    }
  ) =>
    request<TargetDomainItem>(`/domains/${domainId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  verifyDomainLinks: (domainId: number) =>
    request<{ domain: TargetDomainItem; results: Record<string, unknown> }>(
      `/domains/${domainId}/verify-links`,
      { method: "POST" }
    ),
  classifyDomain: (
    domainId: number,
    body: {
      auth_state?: string;
      auto_run_supported?: boolean;
      site_type?: string;
      notes?: string | null;
    }
  ) =>
    request<TargetDomainItem>(`/domains/${domainId}/classification`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  omitDomain: (
    domainId: number,
    body?: { reason?: string; notes?: string | null }
  ) =>
    request<OmitDomainResponse>(`/domains/${domainId}/omit`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  omitDomainByName: (body: {
    domain_or_url: string;
    reason?: string;
    notes?: string | null;
  }) =>
    request<OmitDomainResponse>("/domains/omit-by-name", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  restoreDomain: (domainId: number) =>
    request<{ domain: TargetDomainItem; suppression_removed: boolean }>(
      `/domains/${domainId}/restore`,
      { method: "POST" }
    ),

  // Saved Profiles & Credentials Vault
  listCredentials: (params?: {
    verification_status?: string;
    target_domain_id?: number;
    domain?: string;
    search?: string;
    limit?: number;
    offset?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params?.verification_status) sp.set("verification_status", params.verification_status);
    if (params?.target_domain_id !== undefined) {
      sp.set("target_domain_id", String(params.target_domain_id));
    }
    if (params?.domain) sp.set("domain", params.domain);
    if (params?.search) sp.set("search", params.search);
    if (params?.limit) sp.set("limit", String(params.limit));
    if (params?.offset) sp.set("offset", String(params.offset));
    const q = sp.toString();
    return request<ListCredentialsResponse>(`/credentials${q ? `?${q}` : ""}`);
  },
  createCredential: (body: {
    platform_name: string;
    portal_url: string;
    login_email: string;
    domain?: string;
    login_url?: string;
    profile_url?: string;
    auth_method?: string;
    username?: string;
    password?: string;
    recovery_notes?: string;
    notes?: string;
    verification_status?: string;
    login_verified?: boolean;
  }) =>
    request<PortalCredentialItem>("/credentials", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateCredential: (
    credId: number,
    body: {
      platform_name?: string;
      portal_url?: string;
      login_url?: string | null;
      profile_url?: string | null;
      auth_method?: string;
      login_email?: string;
      username?: string | null;
      password?: string | null;
      recovery_notes?: string | null;
      verification_status?: string;
      notes?: string | null;
    }
  ) =>
    request<PortalCredentialItem>(`/credentials/${credId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteCredential: (credId: number) =>
    request<{ deleted: boolean }>(`/credentials/${credId}`, { method: "DELETE" }),
  revealCredential: (credId: number) =>
    request<RevealedCredentialResponse>(`/credentials/${credId}/reveal`, { method: "POST" }),
  verifyCredential: (
    credId: number,
    body?: {
      login_verified?: boolean;
      profile_url_verified?: boolean;
      backlink_verified?: boolean;
      verified_rel?: string;
      notes?: string;
      run_live_link_check?: boolean;
    }
  ) =>
    request<{ credential: PortalCredentialItem; live_check: Record<string, unknown> | null }>(
      `/credentials/${credId}/verify`,
      {
        method: "POST",
        body: JSON.stringify(body ?? {}),
      }
    ),

  runBacklinkFunnelCheck: (actionId: number, phase: "preflight" | "post" = "post") =>
    request<{ action: BacklinkActionItem; funnel_check_status: string; evidence: Record<string, unknown> }>(
      `/backlinks/actions/${actionId}/funnel-check?phase=${phase}`,
      { method: "POST" }
    ),

  sweepBacklinkFunnelChecks: (limit = 20) =>
    request<{ checked: number; results: Array<Record<string, unknown>> }>(
      `/backlinks/funnel-check/sweep?limit=${limit}`,
      { method: "POST" }
    ),

  getOfficeState: () => request<OfficeRoomStateResponse>("/agents/office"),

  listAgentCycles: (params?: { agent_slug?: string; channel?: string; verdict?: string; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params?.agent_slug) sp.set("agent_slug", params.agent_slug);
    if (params?.channel) sp.set("channel", params.channel);
    if (params?.verdict) sp.set("verdict", params.verdict);
    if (params?.limit) sp.set("limit", String(params.limit));
    const q = sp.toString();
    return request<{ items: AgentTaskCycleItem[]; scorecard: CycleScorecardSummary }>(
      `/agents/cycles${q ? `?${q}` : ""}`
    );
  },

  evaluateAgentCycles: (limit = 30) =>
    request<Record<string, unknown>>(`/agents/cycles/evaluate?limit=${limit}`, {
      method: "POST",
    }),

  rollbackAgentCycle: (cycleId: number) =>
    request<{ cycle: AgentTaskCycleItem; rollback: Record<string, unknown> }>(
      `/agents/cycles/${cycleId}/rollback`,
      { method: "POST" }
    ),

  updateAgentProfile: (
    slug: string,
    body: {
      soul_md?: string;
      instructions_md?: string;
      enabled?: boolean;
      model_override?: string | null;
      clear_model_override?: boolean;
      daily_token_cap?: number;
    }
  ) =>
    request<{ agent: AgentProfileItem }>(`/agents/${encodeURIComponent(slug)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),

  triggerOrchestratorTick: (force = true) =>
    request<Record<string, unknown>>(`/agents/orchestrator/tick?force=${force}`, {
      method: "POST",
    }),
  reconcileAgentTasks: (body?: { dry_run?: boolean; task_ids?: number[]; include_jobs?: boolean }) =>
    request<Record<string, unknown>>("/agents/tasks/reconcile", {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),

  delegateAgentTask: (
    slug: string,
    body: { title: string; objective: string; priority?: number }
  ) =>
    request<{ task: AgentTaskItem }>(`/agents/${encodeURIComponent(slug)}/tasks`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getGrowthCeoDigest: () => request<Record<string, unknown>>("/agents/digest"),

  getOfficeReport: (limit = 10) =>
    request<OfficeBriefReport>(`/agents/report?limit=${limit}`),

  logOfficeReport: (body?: {
    note?: string;
    send_telegram?: boolean;
    capture_snapshot?: boolean;
  }) =>
    request<LogOfficeReportResponse>("/agents/report", {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),

  triggerDailyCeoBrief: (sendTelegram = true) =>
    request<Record<string, unknown>>(`/agents/ceo-brief?send_telegram=${sendTelegram}`, {
      method: "POST",
    }),

  conveneMeeting: (body: { topic: string; participants?: string[] }) =>
    request<{ meeting: AgentMeetingDetail }>("/agents/meetings", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getMeetingDetail: (meetingId: number) =>
    request<{ meeting: AgentMeetingDetail }>(`/agents/meetings/${meetingId}`),

  searchAgentMemory: (params: { q?: string; domain?: string; agent_slug?: string; limit?: number }) => {
    const sp = new URLSearchParams();
    if (params.q) sp.set("q", params.q);
    if (params.domain) sp.set("domain", params.domain);
    if (params.agent_slug) sp.set("agent_slug", params.agent_slug);
    if (params.limit) sp.set("limit", String(params.limit));
    return request<{ items: AgentMemoryItem[] }>(`/agents/memory/search?${sp.toString()}`);
  },

  ingestAgentMemory: (body: {
    memory_type?: string;
    content_text: string;
    domain?: string;
    importance?: number;
  }) =>
    request<{ item: AgentMemoryItem }>("/agents/memory", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  deleteAgentMemory: (memoryId: number) =>
    request<{ deleted: boolean; id: number }>(`/agents/memory/${memoryId}`, {
      method: "DELETE",
    }),
};

export interface TargetDomainItem {
  id: number;
  domain: string;
  display_name: string | null;
  site_type: "directory" | "edu" | "blog" | "github" | "media" | "saas" | "website" | string;
  status: "discovered" | "active" | "engaged" | "won" | "suppressed" | string;
  auth_state?: "unclassified" | "logged_in" | "public_supported" | "login_required" | "blocked" | string;
  auto_run_supported?: boolean;
  blocked_reason?: string | null;
  auth_checked_at?: string | null;
  priority_score: number;
  tags: string[];
  notes: string | null;
  reminder_at: string | null;
  links_live_count: number;
  dofollow_count: number;
  last_activity_at: string | null;
  created_at: string;
  updated_at: string;
  prospects_count?: number;
  actions_count?: number;
  credentials_count?: number;
  active_funnels?: string[];
  best_deliverability_score?: number;
  best_verification_status?: string | null;
  has_session?: boolean;
  needs_attention_count?: number;
  mx_provider?: string | null;
  is_catch_all?: boolean | null;
  robots_txt_status?: string;
  saved_profiles_count?: number;
  email_intel?: {
    domain: string;
    mx_provider: string | null;
    is_catch_all: boolean | null;
    learned_pattern: string | null;
    pattern_confidence: number;
    checked_at: string;
  } | null;
}

export interface ListDomainsResponse {
  domains: TargetDomainItem[];
  total: number;
  limit: number;
  offset: number;
  summary: {
    total_domains: number;
    domains_with_live_links: number;
    by_status: Record<string, number>;
    by_auth_state?: Record<string, number>;
  };
}

export interface OmitDomainResponse {
  domain: TargetDomainItem;
  disqualified_prospects: number;
  cancelled_drafts: number;
  rejected_actions: number;
  cancelled_jobs: number;
  cancel_requested: number;
  closed_tabs: string[];
}

export interface NextBestPlay {
  id: string;
  code: string;
  priority: number;
  title: string;
  reason: string;
  action_type: string;
  funnel: string;
  payload: Record<string, unknown>;
}

export interface PortalCredentialItem {
  id: number;
  target_domain_id: number;
  backlink_action_id: number | null;
  workspace_account_id: number | null;
  domain: string;
  platform_name: string;
  portal_url: string;
  login_url: string | null;
  profile_url: string | null;
  auth_method: "email_otp" | "password" | "magic_link" | "oauth" | string;
  login_email: string;
  username: string | null;
  has_password: boolean;
  password_mask: string | null;
  has_recovery_notes: boolean;
  extra_meta: Record<string, unknown>;
  verification_status:
    | "unverified"
    | "manual_verified"
    | "live_verified"
    | "needs_attention"
    | "suspended"
    | string;
  login_verified: boolean;
  profile_url_verified: boolean;
  backlink_verified: boolean;
  verified_rel: string | null;
  verified_by: string | null;
  verified_at: string | null;
  last_checked_at: string | null;
  notes: string | null;
  created_at: string;
  updated_at: string;
}

export interface ListCredentialsResponse {
  credentials: PortalCredentialItem[];
  total: number;
  limit: number;
  offset: number;
  summary: {
    total: number;
    unverified: number;
    manual_verified: number;
    live_verified: number;
    needs_attention: number;
    suspended: number;
  };
}

export interface RevealedCredentialResponse {
  id: number;
  domain: string;
  platform_name: string;
  login_email: string;
  username: string;
  password: string;
  recovery_notes: string;
  login_url: string | null;
  profile_url: string | null;
}

export interface Domain360Response {
  domain: TargetDomainItem;
  achieved: {
    live_links: Array<{
      source_type: string;
      source_id: number;
      funnel: string;
      result_url: string;
      rel_attribute: string;
      anchor_text?: string | null;
      verified_at: string | null;
    }>;
    verified_profiles: PortalCredentialItem[];
    merged_prs: CodebasePr[];
    positive_replies: ReplyItem[];
  };
  next_plays: NextBestPlay[];
  opportunities: Array<{
    kind: "prospect" | "backlink_action" | string;
    id: number;
    funnel: string;
    action_type?: string;
    target_url: string;
    broken_url?: string | null;
    result_url?: string | null;
    rel_attribute?: string | null;
    anchor_text?: string | null;
    suggested_tool_url?: string | null;
    status: string;
    link_status?: string | null;
    contact_email?: string | null;
    email_verification_status?: string | null;
    needs_human_reason?: string | null;
    screenshot_path?: string | null;
    last_paused_url?: string | null;
    notes?: string | null;
    verified_at?: string | null;
    updated_at: string;
  }>;
  contacts: Array<{
    email: string;
    name: string | null;
    role: string | null;
    source: string;
    confidence: number;
    verification_status: string;
    deliverability_score: number;
    mx_provider: string | null;
    is_catch_all: boolean | null;
    prospect_id: number;
    is_primary: boolean;
  }>;
  drafts: Draft[];
  emails_sent: Array<{
    id: number;
    to_email: string;
    from_email: string;
    subject: string;
    status: string;
    step_number: number;
    sent_at: string | null;
    created_at: string;
  }>;
  replies: ReplyItem[];
  credentials: PortalCredentialItem[];
  browser_sessions: Array<
    BacklinkBrowserSessionInfo & {
      hours_remaining: number | null;
      platform_name?: string | null;
      profile_url?: string | null;
      logged_in_confirmed?: boolean;
    }
  >;
  timeline: Array<{
    ts: string | null;
    type: string;
    title: string;
    detail: string | null;
  }>;
}

export interface SharedBrowserTab {
  id: string;
  title: string;
  url: string;
}

export interface SharedBrowserLease {
  lease_state: "idle" | "human_control" | "bot_control" | string;
  holder_id: string | null;
  action_id: number | null;
  current_url: string | null;
  active_tab_id: string | null;
  cancel_requested: boolean;
  remaining_seconds: number | null;
  last_heartbeat_at: string | null;
  expires_at: string | null;
  updated_at: string;
}

export interface BrowserProxyConfig {
  enabled: boolean;
  fail_closed: boolean;
  label: string;
  protocol: "http" | "https" | "socks5" | "socks5h";
  host: string;
  port: number;
  bypass_hosts: string[];
  has_credentials: boolean;
  username_masked: string | null;
  last_tested_ip: string | null;
  last_tested_at: string | null;
  last_test_ok: boolean | null;
  last_test_latency_ms: number | null;
  last_test_error: string | null;
  relay_reachable: boolean;
  relay_configured: boolean;
  relay_mode: string;
}

export interface BrowserProxyTestResult {
  ok: boolean;
  exit_ip: string | null;
  latency_ms: number;
  error: string | null;
  tested_at: string;
  mode: string;
}

export interface SharedBrowserTabBinding {
  tab_id: string;
  action_id: number;
  target_domain: string;
  target_url: string;
  launch_url: string;
  funnel: string;
  action_type: string;
  needs_human_reason: string | null;
  status: string;
  queue_state: "awaiting_human" | "enqueued" | "verified";
}

export interface SharedBrowserStatus {
  enabled: boolean;
  mode: "novnc_proxy" | "cdp_screencast";
  running: boolean;
  browser_version: string | null;
  lease: SharedBrowserLease;
  tabs: SharedBrowserTab[];
  active_tab: SharedBrowserTab | null;
  tab_bindings?: Record<string, SharedBrowserTabBinding>;
  tab_budget?: {
    bot_tabs_open: number;
    human_tabs_open: number;
    max_bot_tabs: number;
    max_human_tabs: number;
    total_tabs_open: number;
  };
  logged_in_domains: Array<BacklinkBrowserSessionInfo & {
    platform_name?: string | null;
    profile_url?: string | null;
    logged_in_confirmed?: boolean;
    profile_synced_at?: string | null;
  }>;
  proxy: BrowserProxyConfig;
}

export interface SharedBrowserContext {
  domain: string | null;
  target_domain?: TargetDomainItem | null;
  brand_kit: Partial<BrandKit>;
  session: (BacklinkBrowserSessionInfo & {
    platform_name?: string | null;
    profile_url?: string | null;
    logged_in_confirmed?: boolean;
    profile_synced_at?: string | null;
  }) | null;
  credentials?: PortalCredentialItem[];
  bound_action?: BacklinkActionItem | null;
  actions: BacklinkActionItem[];
}

export interface EmailVerificationResult {
  email: string;
  status: "verified" | "risky" | "guess" | "invalid" | "unverified" | string;
  provider: string;
  mx_provider: string | null;
  is_catch_all: boolean | null;
  detail: string | null;
  checked_at: string;
  cached?: boolean;
}

export interface VerifyBatchResponse {
  requested: number;
  summary: {
    verified: number;
    risky: number;
    guess: number;
    invalid: number;
    skipped: number;
    errors: number;
  };
  results: (Prospect & Record<string, unknown>)[];
}

export interface VerifierStatusResponse {
  keyless_mx: boolean;
  smtp_control_probe: boolean;
  api_providers: string[];
  has_external_api: boolean;
  daily_quota: {
    date_pt: string;
    used: number;
    limit: number;
    remaining: number;
  };
  cache_ttl_days: number;
  prospect_counts: Record<string, number>;
  lychee: {
    available: boolean;
    binary: string;
    cache_dir: string;
  };
}

export interface SeoAuditIssueItem {
  id: number;
  audit_id: number;
  category: string;
  rule_id: string;
  severity: "critical" | "high" | "medium" | "low" | "info" | string;
  title: string;
  evidence: string;
  recommended_fix: string;
  auto_fixable: boolean;
  status: string;
  bug_report_id: number | null;
  remediation_artifact_path?: string | null;
  created_at: string;
}

export interface SeoAuditItem {
  id: number;
  page_url: string;
  audit_type?: string;
  http_status: number;
  canonical_url: string | null;
  is_noindex: boolean;
  overall_score: number;
  technical_score: number;
  onpage_score: number;
  schema_score: number;
  geo_score: number;
  cwv_source?: string | null;
  cwv_lcp_ms?: number | null;
  cwv_inp_ms?: number | null;
  cwv_cls?: number | null;
  cwv_performance_score?: number | null;
  spa_hydration_json?: {
    rendered?: boolean;
    canonical_drift?: boolean;
    noindex_drift?: boolean;
    pre_js_canonical?: string | null;
    post_js_canonical?: string | null;
    pre_js_noindex?: boolean;
    post_js_noindex?: boolean;
    pre_js_schemas?: string[];
    post_js_schemas?: string[];
    pre_js_word_count?: number;
    post_js_word_count?: number;
  } | null;
  geo_breakdown: {
    pillars?: {
      citability: number;
      structural_readability: number;
      authority_eeat: number;
      multi_modal: number;
      technical_ai_access: number;
    };
    crawler_access?: {
      robots_txt_present: boolean;
      search_index: Record<string, boolean>;
      search_citability: Record<string, boolean>;
      training: Record<string, boolean>;
      citability_blocked_bots: string[];
      training_blocked_bots: string[];
    };
    llms_txt_present?: boolean;
    llms_txt_note?: string;
    anti_gaming_clean?: boolean;
    anti_gaming_flags?: string[];
    word_count?: number;
    catalog_indexable_total?: number;
    sitemap_urls_total?: number;
    missing_from_sitemap_count?: number;
    confirmed_non_indexable_leaks_count?: number;
    redirect_urls?: string[];
    error_urls?: string[];
    non_self_canonical_urls?: string[];
    accidental_noindex_urls?: string[];
    missing_from_sitemap_sample?: string[];
    confirmed_non_indexable_leaks_sample?: string[];
    redirect_chain?: Array<Record<string, unknown>>;
    hreflang?: {
      count?: number;
      invalid_codes?: string[];
    };
  };
  detected_schemas: string[];
  issues_count_critical: number;
  issues_count_high: number;
  linked_pr_id: number | null;
  audited_at: string;
  cached?: boolean;
  issues?: SeoAuditIssueItem[];
}

export interface SeoAuditSummary {
  total_audits: number;
  avg_overall_score: number;
  avg_geo_score: number;
  total_critical: number;
  total_high: number;
}

export interface SeoProposePrResponse {
  audit_id: number;
  dry_run: boolean;
  patch_result: {
    success?: boolean;
    dry_run?: boolean;
    branch?: string;
    files_changed?: string[];
    diff?: string;
    pr_url?: string;
    codebase_pr_id?: number;
  } | null;
  operations: Array<{
    relative_path?: string;
    content?: string;
    [key: string]: unknown;
  }>;
  remediation_proposals: {
    rule_id: string;
    title: string;
    recommended_fix: string;
    target_surface: string;
    suggested_json_ld?: Record<string, unknown>;
    suggested_meta_description?: string;
  }[];
  message?: string;
}

export interface CatalogFacetItem {
  value: string;
  count: number;
}

export interface CatalogSummaryResponse {
  site_base_url: string;
  catalog_path: string | null;
  stats: {
    source: string;
    total_routes: number;
    indexable_routes: number;
    indexable_pct?: number;
    scraped_at?: string;
  };
  ping: {
    status: string;
    items?: number;
    indexable_routes?: number;
    scraped_at?: string;
    error?: string;
  };
  scrape_stats: {
    physical_converter_pairs?: number;
    currency_pairs?: number;
    standalone_tools?: number;
    categories?: number;
    disciplines?: number;
    missing_bundles?: string[];
    sitemaps?: Record<string, number>;
  };
  facets: {
    route_types: CatalogFacetItem[];
    categories: CatalogFacetItem[];
  };
}

export interface CatalogRouteItem {
  slug: string;
  url: string;
  title: string;
  route_type: string;
  category: string | null;
  is_indexable: boolean;
  tags: string[];
}

export interface CatalogRoutesResponse {
  items: CatalogRouteItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface CatalogMatchItem {
  slug: string;
  url: string;
  title: string;
  score: number;
  passes_threshold: boolean;
}

export interface CatalogMatchResponse {
  matches: CatalogMatchItem[];
  elapsed_ms: number;
}

export interface CatalogSyncResponse {
  synced: boolean;
  elapsed_seconds: number;
  output_path: string;
  summary: CatalogSummaryResponse;
}

export interface AgentProfileItem {
  id: number;
  slug: string;
  name: string;
  role_title: string;
  department: string;
  is_orchestrator: boolean;
  enabled: boolean;
  soul_md: string;
  instructions_md: string;
  model_override: string | null;
  daily_token_cap: number;
  status: string;
  current_task_id: number | null;
  current_activity: string | null;
  last_heartbeat_at: string | null;
  updated_at: string;
}

export interface AgentTaskItem {
  id: number;
  assigned_agent_slug: string;
  created_by_slug: string;
  title: string;
  objective: string;
  priority: number;
  status: string;
  error_message: string | null;
  created_at: string;
}

export interface SharedContextItem {
  id: number;
  author_agent_slug: string;
  category: string;
  summary_text: string;
  importance: number;
  created_at: string;
}

export interface AgentMeetingMessageItem {
  id: number;
  meeting_id: number;
  speaker_slug: string;
  turn_index: number;
  message_md: string;
  created_at: string;
}

export interface AgentMeetingDetail {
  id: number;
  topic: string;
  called_by_slug: string;
  status: string;
  participants_json: string;
  summary_md: string | null;
  action_items_json: string;
  started_at: string;
  ended_at: string | null;
  messages?: AgentMeetingMessageItem[];
}

export interface AgentMemoryItem {
  id: number;
  memory_type: string;
  author_agent: string;
  domain: string | null;
  content_text: string;
  importance: number;
  access_count: number;
  created_at: string;
  rag_score?: number;
}

export interface AgentTaskCycleItem {
  id: number;
  task_id: number | null;
  parent_cycle_id: number | null;
  agent_slug: string;
  channel: string;
  entity_type: string;
  entity_id: string;
  iteration: number;
  max_iterations: number;
  assigned_task_json: string;
  aimed_result_json: string;
  baseline_snapshot_json: string;
  gained_result_json: string | null;
  drawback_json: string | null;
  reevaluation_verdict: string;
  reevaluation_phase: string;
  reevaluation_due_at: string | null;
  evaluated_at: string | null;
  cooldown_until: string | null;
  created_at: string;
  updated_at: string;
}

export interface CycleScorecardSummary {
  total_cycles: number;
  by_agent: Array<{
    agent_slug: string;
    total: number;
    keep: number;
    iterate: number;
    rollback: number;
    pending: number;
    escalate_human_browser: number;
    discard_target: number;
    total_cost_usd: number;
  }>;
  by_channel: Record<
    string,
    {
      total: number;
      keep: number;
      iterate: number;
      rollback: number;
      pending: number;
      escalate_human_browser: number;
      discard_target: number;
    }
  >;
}

export interface GrowthCeoPaceDigest {
  north_star_goal_id: number | null;
  north_star_status: string;
  target_mau: number;
  current_mau: number;
  period_start: string;
  period_end: string;
  elapsed_days: number;
  days_remaining: number;
  sprint_expired: boolean;
  daily_pace_gap_to_100k: number;
  week_phase: string;
  mau_7d_ago: number | null;
  mau_7d_delta_pct: number | null;
  mau_source: string;
  gsc_max_date: string | null;
  top_5_gaining_urls: Array<{ page_url: string; net_gain: number; recent_7d_total: number }>;
  top_5_striking_distance_urls: Array<{
    page_url: string;
    gsc_impressions: number;
    gsc_ctr: number;
    gsc_position: number | null;
    top_query: string | null;
  }>;
  channel_roi_30d?: {
    onpage_seo?: { cycles_evaluated: number; keep: number; rollback: number; pass_rate: number };
    email_outreach?: { emails_sent_30d: number; replies_30d: number; wins_30d: number; bounce_rate_30d: number };
    offpage_funnels?: Record<
      string,
      {
        attempts_30d: number;
        wins_30d: number;
        cost_usd: number;
        win_rate: number;
        cost_per_win: number;
        velocity_tier: string;
        paused: boolean;
      }
    >;
  };
  recommended_priority_shift: string;
}

export interface OfficeBriefReportMetrics {
  mau_28d: number;
  target_mau: number;
  mau_7d_delta_pct: number | null;
  days_remaining: number;
  daily_pace_gap_to_100k: number;
  gsc_clicks_7d: number;
  ga4_sessions_7d: number;
  verified_live_backlinks: number;
  onpage_keeps: number;
  onpage_rollbacks: number;
  total_cycles: number;
  emails_sent_7d: number;
  replies_received_7d: number;
  links_won_7d: number;
  bounce_rate_7d: number;
  usd_spent_today: number;
  usd_daily_cap: number;
  tokens_used_today: number;
  pending_human_verifications: number;
  pending_approvals: number;
  active_agents_count: number;
  total_agents_count: number;
  completed_tasks_count: number;
  running_tasks_count: number;
  queued_tasks_count: number;
  failed_tasks_count: number;
  failed_jobs_count: number;
  pending_human_browser?: number;
  pending_human_manual?: number;
  offpage_keeps?: number;
  alerts?: string[];
}

export interface OfficeBriefTaskErrorItem {
  id: number;
  agent_slug: string;
  title: string;
  error_message: string;
  created_at: string;
}

export interface OfficeBriefJobErrorItem {
  id: number;
  job_type: string;
  status: string;
  error_message: string;
  updated_at: string;
}

export interface OfficeBriefReportLogItem {
  id: number;
  author: string;
  headline: string;
  note: string | null;
  summary_text: string;
  markdown: string | null;
  telegram_sent: boolean;
  snapshot_saved: boolean;
  logged_at: string;
}

export interface OfficeBriefReport {
  generated_at: string;
  headline: string;
  summary_text: string;
  markdown: string;
  priority_shift: string;
  priorities: string[];
  metrics: OfficeBriefReportMetrics;
  recent_task_errors: OfficeBriefTaskErrorItem[];
  recent_job_errors: OfficeBriefJobErrorItem[];
  latest_logged_report: OfficeBriefReportLogItem | null;
  report_logs: OfficeBriefReportLogItem[];
}

export interface LogOfficeReportResponse {
  logged_entry: SharedContextItem | null;
  telegram_sent: boolean;
  snapshot_saved: boolean;
  snapshot_error: string | null;
  brief_report: OfficeBriefReport;
}

export interface OfficeRoomStateResponse {
  agents: AgentProfileItem[];
  tasks: AgentTaskItem[];
  meetings: AgentMeetingDetail[];
  shared_context: SharedContextItem[];
  cycles?: AgentTaskCycleItem[];
  cycle_scorecard?: CycleScorecardSummary;
  ceo_pace?: GrowthCeoPaceDigest | null;
  brief_report?: OfficeBriefReport | null;
  usage: {
    global: {
      input_tokens: number;
      cached_tokens: number;
      output_tokens: number;
      total_tokens: number;
      est_cost_usd: number;
      calls: number;
    };
    by_agent: Array<{
      agent_slug: string;
      total_tokens: number;
      est_cost_usd: number;
      calls: number;
    }>;
    daily_token_budget: number;
    daily_usd_cap: number;
    llm_configured: boolean;
  };
}

export interface KeywordStatusResponse {
  date_pt: string;
  needs_reauth?: boolean;
  missing_scopes?: string[];
  keyword_planner: {
    configured: boolean;
    api_version?: string;
    has_oauth_scope: boolean;
    account_label: string | null;
    used_today: number;
    daily_limit: number;
    remaining: number;
  };
  indexing_api: {
    has_oauth_scope: boolean;
    account_label: string | null;
    used_today: number;
    daily_limit: number;
    remaining: number;
  };
  google_cse: {
    configured: boolean;
    used_today: number;
    daily_limit: number;
    remaining: number;
    scout_reserve?: number;
  };
}

export interface KeywordIdeaItem {
  keyword: string;
  avg_monthly_searches: number;
  competition: string;
  competition_index: number | null;
  low_top_of_page_bid: number | null;
  high_top_of_page_bid: number | null;
  low_hanging_score: number;
  gsc_position: number | null;
  gsc_impressions: number;
  gsc_page_url: string | null;
  weak_serp_slots: number;
  serp_competitors: Array<{ rank: number; url: string; domain: string; title: string }>;
  is_low_hanging: boolean;
}

export interface KeywordResearchResponse {
  configured: boolean;
  seeds: string[];
  page_url: string | null;
  total: number;
  low_hanging_count: number;
  serp_skipped_reserve?: boolean;
  keywords: KeywordIdeaItem[];
}

export interface IndexNowResponse {
  total: number;
  submitted: number;
  canonical_host?: string;
  site_url: string;
  results: Array<{
    url: string;
    inspection?: { index_verdict?: string; coverage_state?: string | null } | null;
    indexing?: { url: string; type: string; notify_time?: string | null } | null;
    skipped_reason?: string | null;
    error?: string | null;
  }>;
}
