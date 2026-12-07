import React, { useEffect, useState } from "react";
import {
  Eye,
  Inbox,
  Mail,
  MailOpen,
  Paperclip,
  PenSquare,
  RefreshCw,
  Reply,
  Search,
  Send,
  ShieldAlert,
  X,
} from "lucide-react";
import {
  api,
  GmailThreadDetail,
  GmailThreadMessage,
  GmailThreadSummary,
  WorkspaceAccount,
} from "../api/client";
import { Card } from "../components/ui";

function extractReplyEmail(rawFrom: string): string {
  const m = rawFrom.match(/<([^>]+)>/);
  return (m ? m[1] : rawFrom).trim();
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function buildSafeSrcDoc(html: string, allowExternalImages: boolean): string {
  const imgSrc = allowExternalImages ? "https: http: data:" : "data:";
  const csp = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src ${imgSrc}; font-src data:;">`;
  const base = `<base target="_blank" rel="noopener noreferrer">`;
  return `<!DOCTYPE html><html><head><meta charset="utf-8">${csp}${base}<style>body{font-family:system-ui,-apple-system,sans-serif;font-size:13px;line-height:1.5;color:#1e293b;margin:12px;word-break:break-word;}img{max-width:100%;height:auto;}</style></head><body>${html}</body></html>`;
}

function makeUuid(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `req-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function MailboxView({
  onNotify,
  onNavigate,
  initialThread,
  onClearInitialThread,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  initialThread?: { accountId?: number; threadId?: string } | null;
  onClearInitialThread?: () => void;
}) {
  const [accounts, setAccounts] = useState<WorkspaceAccount[]>([]);
  const [selectedAccountId, setSelectedAccountId] = useState<number | null>(null);
  const [folder, setFolder] = useState<"inbox" | "sent" | "all">("inbox");
  const [searchInput, setSearchInput] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const [threads, setThreads] = useState<GmailThreadSummary[]>([]);
  const [nextPageToken, setNextPageToken] = useState<string | null>(null);
  const [loadingList, setLoadingList] = useState(false);

  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  const [threadDetail, setThreadDetail] = useState<GmailThreadDetail | null>(null);
  const [loadingThread, setLoadingThread] = useState(false);
  const [htmlModeByMsg, setHtmlModeByMsg] = useState<Record<string, boolean>>({});
  const [allowImagesByMsg, setAllowImagesByMsg] = useState<Record<string, boolean>>({});

  // Compose / In-Thread Reply state
  const [composeOpen, setComposeOpen] = useState(false);
  const [composeAccountId, setComposeAccountId] = useState<number | null>(null);
  const [toEmail, setToEmail] = useState("");
  const [subject, setSubject] = useState("");
  const [bodyText, setBodyText] = useState("");
  const [replyThreadId, setReplyThreadId] = useState<string | null>(null);
  const [inReplyTo, setInReplyTo] = useState<string | null>(null);
  const [references, setReferences] = useState<string | null>(null);
  const [includeUnsubscribe, setIncludeUnsubscribe] = useState(false);
  const [sending, setSending] = useState(false);
  const [clientRequestId, setClientRequestId] = useState<string>(() => makeUuid());

  const activeAccount = accounts.find((a) => a.id === selectedAccountId) ?? null;
  const sendableAccounts = accounts.filter((a) => a.account_role !== "workspace_ops");
  const composeAccount = sendableAccounts.find((a) => a.id === composeAccountId) ?? null;
  const isSelectedOpsOnly = activeAccount?.account_role === "workspace_ops";
  const hasModifyScope =
    activeAccount?.scopes.some((s) => s.includes("gmail.modify")) ?? false;

  const loadAccounts = async () => {
    try {
      const res = await api.listWorkspaces();
      const active = res.workspaces.filter((w) => w.status === "active");
      setAccounts(active);
      if (initialThread?.accountId && active.some((a) => a.id === initialThread.accountId)) {
        setSelectedAccountId(initialThread.accountId);
      } else if (active.length > 0 && !active.some((a) => a.id === selectedAccountId)) {
        setSelectedAccountId(active[0].id);
      }
      const firstSendable = active.find((a) => a.account_role !== "workspace_ops");
      if (firstSendable && !active.some((a) => a.id === composeAccountId && a.account_role !== "workspace_ops")) {
        setComposeAccountId(firstSendable.id);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load Workspace accounts", "error");
    }
  };

  const loadThreads = async (accountId: number, pageToken?: string | null) => {
    setLoadingList(true);
    try {
      const res = await api.listWorkspaceThreads(accountId, {
        folder,
        q: appliedQuery || undefined,
        limit: 25,
        page_token: pageToken ?? undefined,
      });
      setThreads((prev) => (pageToken ? [...prev, ...res.threads] : res.threads));
      setNextPageToken(res.next_page_token);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load Gmail threads", "error");
    } finally {
      setLoadingList(false);
    }
  };

  const openThread = async (accountId: number, threadId: string, clearUnreadIfAllowed = true) => {
    setSelectedThreadId(threadId);
    setLoadingThread(true);
    try {
      const detail = await api.getWorkspaceThread(accountId, threadId);
      setThreadDetail(detail);
      const acct = accounts.find((a) => a.id === accountId);
      const canModify = acct?.scopes.some((s) => s.includes("gmail.modify")) ?? false;
      if (clearUnreadIfAllowed && detail.is_unread && canModify) {
        await api.markWorkspaceThreadRead(accountId, threadId, false);
        setThreadDetail((prev) => (prev ? { ...prev, is_unread: false } : prev));
        setThreads((prev) =>
          prev.map((t) => (t.id === threadId ? { ...t, is_unread: false } : t))
        );
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to open email thread", "error");
    } finally {
      setLoadingThread(false);
    }
  };

  useEffect(() => {
    void loadAccounts();
  }, []);

  useEffect(() => {
    if (selectedAccountId === null) return;
    setSelectedThreadId(null);
    setThreadDetail(null);
    void loadThreads(selectedAccountId);
  }, [selectedAccountId, folder, appliedQuery]);

  useEffect(() => {
    if (initialThread?.accountId && initialThread?.threadId && selectedAccountId === initialThread.accountId) {
      void openThread(initialThread.accountId, initialThread.threadId, false);
      onClearInitialThread?.();
    }
  }, [initialThread, selectedAccountId]);

  const openNewCompose = () => {
    if (isSelectedOpsOnly || !composeAccount) return;
    setComposeAccountId(
      activeAccount && activeAccount.account_role !== "workspace_ops"
        ? activeAccount.id
        : sendableAccounts[0]?.id ?? null
    );
    setToEmail("");
    setSubject("");
    setBodyText("");
    setReplyThreadId(null);
    setInReplyTo(null);
    setReferences(null);
    setIncludeUnsubscribe(false);
    setClientRequestId(makeUuid());
    setComposeOpen(true);
  };

  const openReplyInThread = (msg: GmailThreadMessage) => {
    if (!activeAccount || isSelectedOpsOnly) return;
    const replyTarget = extractReplyEmail(
      msg.labels.includes("SENT") ? msg.to || msg.from : msg.from
    );
    setComposeAccountId(activeAccount.id);
    setToEmail(replyTarget);
    setSubject(msg.subject.toLowerCase().startsWith("re:") ? msg.subject : `Re: ${msg.subject}`);
    setBodyText("");
    setReplyThreadId(msg.thread_id);
    setInReplyTo(msg.message_id || null);
    setReferences(
      [msg.references, msg.message_id].filter((v) => Boolean(v)).join(" ") || null
    );
    setIncludeUnsubscribe(false);
    setClientRequestId(makeUuid());
    setComposeOpen(true);
  };

  const handleToggleUnread = async () => {
    if (!activeAccount || !threadDetail || !hasModifyScope) return;
    const targetUnread = !threadDetail.is_unread;
    try {
      await api.markWorkspaceThreadRead(activeAccount.id, threadDetail.id, targetUnread);
      setThreadDetail({ ...threadDetail, is_unread: targetUnread });
      setThreads((prev) =>
        prev.map((t) => (t.id === threadDetail.id ? { ...t, is_unread: targetUnread } : t))
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to update read status", "error");
    }
  };

  const handleSendManual = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!composeAccount || sending) return;
    setSending(true);
    try {
      await api.sendManualEmail(composeAccount.id, {
        to_email: toEmail.trim(),
        subject: subject.trim(),
        body_text: bodyText,
        gmail_thread_id: replyThreadId,
        in_reply_to: inReplyTo,
        references,
        include_unsubscribe: includeUnsubscribe,
        idempotency_key: clientRequestId,
      });
      onNotify(`Sent email to ${toEmail.trim()} via ${composeAccount.email_address}`);
      setComposeOpen(false);
      setClientRequestId(makeUuid());
      if (selectedAccountId !== null) {
        void loadThreads(selectedAccountId);
        if (replyThreadId) {
          void openThread(selectedAccountId, replyThreadId, false);
        }
      }
      void loadAccounts();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Manual send failed", "error");
    } finally {
      setSending(false);
    }
  };

  if (accounts.length === 0) {
    return (
      <Card
        title="Gmail & Google Workspace Mailbox"
        subtitle="View threads and send manual 1-to-1 emails"
      >
        <p className="text-sm text-slate-600 mb-3">
          No active connected Gmail or Google Workspace accounts found yet.
        </p>
        <button
          onClick={() => onNavigate("workspaces")}
          className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium"
        >
          Go to Workspaces &amp; Connect Account
        </button>
      </Card>
    );
  }

  return (
    <div className="space-y-4">
      <div className="bg-white rounded-xl border border-slate-200 p-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={selectedAccountId ?? ""}
            onChange={(e) => setSelectedAccountId(Number(e.target.value))}
            className="px-3 py-1.5 rounded-lg border border-slate-300 text-xs font-medium bg-white"
          >
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.label} — {a.email_address} ({a.account_role})
              </option>
            ))}
          </select>

          <div className="flex rounded-lg border border-slate-200 overflow-hidden text-xs">
            {(["inbox", "sent", "all"] as const).map((f) => (
              <button
                key={f}
                onClick={() => setFolder(f)}
                className={`px-3 py-1.5 font-medium capitalize ${
                  folder === f ? "bg-slate-900 text-white" : "bg-white text-slate-600 hover:bg-slate-50"
                }`}
              >
                {f === "all" ? "All Mail" : f}
              </button>
            ))}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              setAppliedQuery(searchInput.trim());
            }}
            className="flex items-center gap-1"
          >
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2" />
              <input
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="Search Gmail (e.g. from:alice)"
                className="pl-8 pr-3 py-1.5 rounded-lg border border-slate-300 text-xs w-52"
              />
            </div>
            <button
              type="submit"
              className="px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs hover:bg-slate-50"
            >
              Find
            </button>
          </form>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={() => selectedAccountId !== null && void loadThreads(selectedAccountId)}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loadingList ? "animate-spin" : ""}`} /> Refresh
          </button>
          <button
            onClick={openNewCompose}
            disabled={isSelectedOpsOnly || sendableAccounts.length === 0}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-45 disabled:cursor-not-allowed text-white text-xs font-medium"
          >
            <PenSquare className="w-3.5 h-3.5" /> Compose Email
          </button>
        </div>
      </div>

      {isSelectedOpsOnly && (
        <div className="bg-amber-50 border border-amber-200 rounded-xl px-4 py-2.5 flex items-center justify-between gap-3 text-xs text-amber-900">
          <div className="flex items-center gap-2">
            <ShieldAlert className="w-4 h-4 shrink-0" />
            <span>
              <strong>Read-Only Account ({activeAccount?.label}):</strong> Accounts with role{" "}
              <code>workspace_ops</code> can view emails but cannot send. Switch role to{" "}
              <code>both</code> or <code>outreach</code> to enable Compose &amp; Reply.
            </span>
          </div>
          <button
            onClick={() => onNavigate("workspaces")}
            className="px-2.5 py-1 rounded bg-amber-700 text-white font-medium shrink-0"
          >
            Open Workspaces
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <div className="lg:col-span-5 space-y-2">
          <Card title="Conversations" subtitle={`${threads.length} loaded`}>
            <div className="space-y-2 max-h-[65vh] overflow-y-auto pr-1">
              {threads.map((t) => {
                const isSelected = selectedThreadId === t.id;
                return (
                  <button
                    key={t.id}
                    onClick={() => selectedAccountId !== null && void openThread(selectedAccountId, t.id)}
                    className={`w-full text-left p-3 rounded-xl border transition ${
                      isSelected
                        ? "border-indigo-500 bg-indigo-50/40"
                        : "border-slate-200 bg-white hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span
                        className={`text-xs truncate ${
                          t.is_unread ? "font-bold text-slate-900" : "font-medium text-slate-700"
                        }`}
                      >
                        {t.is_unread && (
                          <span className="inline-block w-2 h-2 rounded-full bg-indigo-600 mr-1.5" />
                        )}
                        {folder === "sent" ? `To: ${t.to || "(unknown)"}` : t.from || "(unknown)"}
                      </span>
                      <span className="text-[11px] text-slate-500 shrink-0">
                        {t.message_count > 1 ? `(${t.message_count}) ` : ""}
                        {t.date.slice(0, 16)}
                      </span>
                    </div>
                    <p
                      className={`text-xs mt-1 truncate ${
                        t.is_unread ? "font-semibold text-slate-900" : "text-slate-800"
                      }`}
                    >
                      {t.subject || "(no subject)"}
                    </p>
                    <p className="text-xs text-slate-500 mt-0.5 line-clamp-2">{t.snippet}</p>
                  </button>
                );
              })}
              {threads.length === 0 && !loadingList && (
                <p className="text-xs text-slate-500 py-4 text-center">No threads found in {folder}.</p>
              )}
              {nextPageToken && selectedAccountId !== null && (
                <button
                  onClick={() => void loadThreads(selectedAccountId, nextPageToken)}
                  disabled={loadingList}
                  className="w-full py-2 text-xs font-medium text-indigo-600 hover:bg-indigo-50 rounded-lg border border-indigo-200"
                >
                  Load Older Threads
                </button>
              )}
            </div>
          </Card>
        </div>

        <div className="lg:col-span-7">
          {loadingThread ? (
            <Card>
              <p className="text-sm text-slate-500 py-8 text-center">Loading thread...</p>
            </Card>
          ) : threadDetail ? (
            <Card
              title={threadDetail.subject || "(no subject)"}
              subtitle={`Thread ID: ${threadDetail.id} · ${threadDetail.messages.length} message(s)`}
              actions={
                <div className="flex items-center gap-2">
                  {hasModifyScope && (
                    <button
                      onClick={() => void handleToggleUnread()}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs"
                    >
                      {threadDetail.is_unread ? (
                        <>
                          <MailOpen className="w-3.5 h-3.5" /> Mark Read
                        </>
                      ) : (
                        <>
                          <Mail className="w-3.5 h-3.5" /> Mark Unread
                        </>
                      )}
                    </button>
                  )}
                  <button
                    onClick={() => {
                      const lastMsg = threadDetail.messages[threadDetail.messages.length - 1];
                      if (lastMsg) openReplyInThread(lastMsg);
                    }}
                    disabled={isSelectedOpsOnly}
                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-45 text-white text-xs font-medium"
                  >
                    <Reply className="w-3.5 h-3.5" /> Reply
                  </button>
                </div>
              }
            >
              <div className="space-y-4">
                {threadDetail.messages.map((m) => {
                  const hasHtml = Boolean(m.body_html);
                  const showHtml = htmlModeByMsg[m.id] ?? (hasHtml && !m.body_text);
                  const allowImg = allowImagesByMsg[m.id] ?? false;

                  return (
                    <div key={m.id} className="border border-slate-200 rounded-xl p-4 bg-slate-50/60 space-y-2.5">
                      <div className="flex flex-wrap items-start justify-between gap-2 text-xs">
                        <div>
                          <p className="font-semibold text-slate-900">{m.from}</p>
                          <p className="text-slate-600">To: {m.to}</p>
                          {m.cc && <p className="text-slate-500">Cc: {m.cc}</p>}
                        </div>
                        <div className="flex items-center gap-2 text-slate-500">
                          <span>{m.date}</span>
                          {hasHtml && (
                            <button
                              onClick={() =>
                                setHtmlModeByMsg((prev) => ({ ...prev, [m.id]: !showHtml }))
                              }
                              className="px-2 py-0.5 rounded border border-slate-300 bg-white text-slate-700"
                            >
                              {showHtml ? "View Text" : "View HTML"}
                            </button>
                          )}
                          <button
                            onClick={() => openReplyInThread(m)}
                            disabled={isSelectedOpsOnly}
                            className="px-2 py-0.5 rounded border border-indigo-200 bg-indigo-50 text-indigo-700 disabled:opacity-45"
                          >
                            Reply
                          </button>
                        </div>
                      </div>

                      {m.attachments.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {m.attachments.map((att, idx) => (
                            <span
                              key={`${m.id}-att-${idx}`}
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-white border border-slate-200 text-[11px] text-slate-700"
                            >
                              <Paperclip className="w-3 h-3" /> {att.filename} ({formatBytes(att.size)})
                            </span>
                          ))}
                        </div>
                      )}

                      {m.body_truncated && (
                        <p className="text-[11px] text-amber-700">
                          Message body exceeded 256 KiB preview cap and was truncated.
                        </p>
                      )}

                      {showHtml && m.body_html ? (
                        <div className="space-y-1.5">
                          {!allowImg && (
                            <div className="flex items-center justify-between bg-white border border-slate-200 rounded-lg px-2.5 py-1 text-[11px] text-slate-600">
                              <span>External images blocked to prevent tracking pixels.</span>
                              <button
                                onClick={() =>
                                  setAllowImagesByMsg((prev) => ({ ...prev, [m.id]: true }))
                                }
                                className="inline-flex items-center gap-1 text-indigo-600 font-medium hover:underline"
                              >
                                <Eye className="w-3 h-3" /> Load external images
                              </button>
                            </div>
                          )}
                          <iframe
                            title={`msg-${m.id}`}
                            sandbox="allow-popups allow-popups-to-escape-sandbox"
                            srcDoc={buildSafeSrcDoc(m.body_html, allowImg)}
                            className="w-full min-h-[260px] rounded-lg border border-slate-200 bg-white"
                          />
                        </div>
                      ) : (
                        <pre className="text-xs text-slate-800 whitespace-pre-wrap font-sans bg-white border border-slate-200 rounded-lg p-3">
                          {m.body_text || m.snippet || "(empty message)"}
                        </pre>
                      )}
                    </div>
                  );
                })}
              </div>
            </Card>
          ) : (
            <Card>
              <div className="py-12 text-center text-slate-500 space-y-2">
                <Inbox className="w-8 h-8 mx-auto text-slate-400" />
                <p className="text-sm">Select a conversation on the left to read emails, or click Compose Email.</p>
              </div>
            </Card>
          )}
        </div>
      </div>

      {composeOpen && (
        <div className="fixed inset-0 bg-slate-900/50 z-50 flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl shadow-xl border border-slate-200 w-full max-w-2xl p-6 space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-base font-bold text-slate-900">
                {replyThreadId ? "Reply in Gmail Thread" : "Compose Manual Email"}
              </h2>
              <button
                onClick={() => setComposeOpen(false)}
                className="p-1 rounded hover:bg-slate-100 text-slate-500"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <form onSubmit={handleSendManual} className="space-y-3">
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">From Account</label>
                <select
                  value={composeAccountId ?? ""}
                  onChange={(e) => setComposeAccountId(Number(e.target.value))}
                  disabled={Boolean(replyThreadId)}
                  className="w-full px-3 py-2 border border-slate-300 rounded-lg text-xs bg-white disabled:bg-slate-100"
                >
                  {sendableAccounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.label} &lt;{a.email_address}&gt; — 24h sent: {a.sent_last_24h}/{a.daily_cap}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">To</label>
                <input
                  required
                  type="email"
                  value={toEmail}
                  onChange={(e) => setToEmail(e.target.value)}
                  placeholder="recipient@example.com"
                  className="w-full px-3 py-2 border border-slate-300 rounded-lg text-xs"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Subject</label>
                <input
                  required
                  value={subject}
                  onChange={(e) => setSubject(e.target.value)}
                  placeholder="Subject line"
                  className="w-full px-3 py-2 border border-slate-300 rounded-lg text-xs"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Message</label>
                <textarea
                  required
                  rows={8}
                  value={bodyText}
                  onChange={(e) => setBodyText(e.target.value)}
                  placeholder="Write your message..."
                  className="w-full px-3 py-2 border border-slate-300 rounded-lg text-xs font-sans"
                />
              </div>
              <label className="flex items-center gap-2 text-xs text-slate-700">
                <input
                  type="checkbox"
                  checked={includeUnsubscribe}
                  onChange={(e) => setIncludeUnsubscribe(e.target.checked)}
                />
                Attach RFC 8058 outreach List-Unsubscribe header &amp; footer (leave unchecked for 1-to-1 emails)
              </label>
              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setComposeOpen(false)}
                  className="px-3.5 py-2 rounded-lg border border-slate-300 bg-white text-xs"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={sending || !composeAccount}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-xs font-medium"
                >
                  <Send className="w-3.5 h-3.5" /> {sending ? "Sending..." : "Send Email"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
