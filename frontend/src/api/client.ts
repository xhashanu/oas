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
  warmup_phase: WarmupPhase;
  daily_cap: number;
  is_trial_account: boolean;
  status: string;
  gmail_history_id: string | null;
  token_expires_at: string | null;
  last_synced_at: string | null;
  sent_last_24h: number;
}

export interface Prospect {
  id: number;
  domain: string;
  target_url: string;
  broken_url: string | null;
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
  mx_valid: boolean | null;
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
  sender_domain: string;
  subject: string;
  body_text: string;
  status: string;
  rejection_reason: string | null;
  approved_by: string | null;
  approved_at: string | null;
  created_by: string;
  created_at: string;
  prospect_domain?: string;
  contact_email?: string;
  contact_name?: string;
  target_url?: string;
  broken_url?: string;
  suggested_tool_url?: string;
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
  autonomy_tier: "tier1" | "tier2" | "tier3";
  daily_draft_cap: number;
  max_pages_per_pr: number;
  domain_cooldown_days: number;
  max_contacts_per_domain: number;
  bounce_rate_breaker_pct: number;
  min_send_gap_seconds: number;
  max_send_gap_seconds: number;
  followup_wait_days: number;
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
  pending_actions: {
    drafts_awaiting_approval: number;
    unhandled_replies: number;
  };
  job_counts: Record<string, number>;
  controls: {
    outbound_paused: boolean;
    pause_reason: string | null;
    autonomy_tier: string;
  };
  components: Record<string, unknown>;
  workspaces: WorkspaceAccount[];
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
  const data = text ? (JSON.parse(text) as Record<string, unknown>) : {};
  if (!resp.ok) {
    const detail = typeof data.detail === "string" ? data.detail : resp.statusText;
    const code = typeof data.code === "string" ? data.code : undefined;
    throw new ApiError(detail, resp.status, code);
  }
  return data as T;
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

  listProspects: (params: { status?: string; domain?: string; search?: string; limit?: number; offset?: number }) => {
    const sp = new URLSearchParams();
    if (params.status) sp.set("status", params.status);
    if (params.domain) sp.set("domain", params.domain);
    if (params.search) sp.set("search", params.search);
    if (params.limit) sp.set("limit", String(params.limit));
    if (params.offset !== undefined) sp.set("offset", String(params.offset));
    return request<{ prospects: Prospect[]; total: number }>(`/prospects?${sp.toString()}`);
  },
  createProspect: (body: {
    target_url: string;
    contact_email?: string | null;
    contact_name?: string | null;
    broken_url?: string | null;
    suggested_tool_url?: string | null;
    page_section?: string | null;
    anchor_text?: string | null;
  }) => request<Prospect>("/prospects", { method: "POST", body: JSON.stringify(body) }),

  listDrafts: (status = "pending") => request<{ drafts: Draft[]; total: number }>(`/drafts?status=${encodeURIComponent(status)}&limit=100`),
  createDraft: (body: { prospect_id: number; step_number?: number; custom_subject?: string; custom_body?: string }) =>
    request<Draft>("/drafts", { method: "POST", body: JSON.stringify(body) }),
  editDraft: (id: number, body: { subject?: string; body_text?: string }) =>
    request<Draft>(`/drafts/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  approveDraft: (id: number) => request<Draft>(`/drafts/${id}/approve`, { method: "POST" }),
  rejectDraft: (id: number, reason: string) =>
    request<Draft>(`/drafts/${id}/reject`, { method: "POST", body: JSON.stringify({ reason }) }),
  sendDraftNow: (id: number, account_id?: number) =>
    request<Record<string, unknown>>(`/drafts/${id}/send`, {
      method: "POST",
      body: JSON.stringify({ account_id }),
    }),
  sendBatch: (account_label: string, limit = 5) =>
    request<{ enqueued: number; job_ids: number[] }>("/drafts/send-batch", {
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
  createQuery: (body: { query_text: string; category?: string; priority?: number }) =>
    request<QueryItem>("/queries", { method: "POST", body: JSON.stringify(body) }),
  updateQuery: (id: number, body: Partial<QueryItem>) =>
    request<QueryItem>(`/queries/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteQuery: (id: number) => request<{ deleted: boolean }>(`/queries/${id}`, { method: "DELETE" }),
  runQueryNow: (id: number) => request<{ job: JobItem }>(`/queries/${id}/run`, { method: "POST" }),
  getSearchStatus: () => request<SearchStatusResponse>("/queries/search-status"),
  runTestSearch: (body: { query: string; limit?: number; provider_hint?: string | null }) =>
    request<{
      query: string;
      provider_used: string | null;
      results: TestSearchResultItem[];
      status: SearchStatusResponse;
    }>("/queries/test-search", { method: "POST", body: JSON.stringify(body) }),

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
    request<{ deleted: boolean; id: number; label: string; email_address: string }>(
      `/workspaces/${id}`,
      { method: "DELETE" }
    ),
  getOAuthAuthorizeUrl: (id: number) =>
    request<{ authorize_url: string }>(`/workspaces/${id}/oauth/authorize-url`, { method: "POST" }),
  testWorkspace: (id: number) =>
    request<{ ok: boolean; email_address?: string; history_id?: string }>(`/workspaces/${id}/test`, { method: "POST" }),
  syncWorkspace: (id: number) =>
    request<{ processed: number; auto_suppressed: number; bounces: number }>(`/workspaces/${id}/sync`, { method: "POST" }),
  listWorkspaceThreads: (
    id: number,
    params: { folder?: "inbox" | "sent" | "all"; q?: string; limit?: number; page_token?: string | null }
  ) => {
    const sp = new URLSearchParams();
    if (params.folder) sp.set("folder", params.folder);
    if (params.q) sp.set("q", params.q);
    if (params.limit) sp.set("limit", String(params.limit));
    if (params.page_token) sp.set("page_token", params.page_token);
    return request<{
      threads: GmailThreadSummary[];
      next_page_token: string | null;
      result_size_estimate: number;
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
};
