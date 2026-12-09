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
  ShieldCheck,
} from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { ClickableCard } from "@astryxdesign/core/ClickableCard";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  EmailVerificationResult,
  GmailThreadDetail,
  GmailThreadMessage,
  GmailThreadSummary,
  WorkspaceAccount,
} from "../api/client";
import { LoadingState, StatusBadge } from "../components/ui";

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
  return `<!DOCTYPE html><html><head><meta charset="utf-8">${csp}${base}<style>body{font-family:system-ui,-apple-system,sans-serif;font-size:13px;line-height:1.5;color:#18181b;margin:12px;word-break:break-word;}img{max-width:100%;height:auto;}</style></head><body>${html}</body></html>`;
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
  initialComposeTo,
  onClearComposeTo,
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  initialThread?: { accountId?: number; threadId?: string } | null;
  onClearInitialThread?: () => void;
  initialComposeTo?: string | null;
  onClearComposeTo?: () => void;
  embedded?: boolean;
}) {
  const [accounts, setAccounts] = useState<WorkspaceAccount[]>([]);
  const [selectedAccountId, setSelectedAccountId] = useState<number | null>(null);
  const [folder, setFolder] = useState<"inbox" | "sent" | "all">("inbox");
  const [searchInput, setSearchInput] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const [threads, setThreads] = useState<GmailThreadSummary[]>([]);
  const [nextPageToken, setNextPageToken] = useState<string | null>(null);
  const [loadingList, setLoadingList] = useState(false);
  const [syncingInbox, setSyncingInbox] = useState(false);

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
  const [verifyingCompose, setVerifyingCompose] = useState(false);
  const [composeVerifyRes, setComposeVerifyRes] = useState<EmailVerificationResult | null>(null);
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
      if (
        firstSendable &&
        !active.some((a) => a.id === composeAccountId && a.account_role !== "workspace_ops")
      ) {
        setComposeAccountId(firstSendable.id);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load Workspace accounts", "error");
    }
  };

  const loadThreads = async (accountId: number, pageToken?: string | null, forceRefresh = false) => {
    setLoadingList(true);
    try {
      const res = await api.listWorkspaceThreads(accountId, {
        folder,
        q: appliedQuery || undefined,
        limit: 25,
        page_token: pageToken ?? undefined,
        refresh: forceRefresh,
      });
      setThreads((prev) => (pageToken ? [...prev, ...res.threads] : res.threads));
      setNextPageToken(res.next_page_token);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load Gmail threads", "error");
    } finally {
      setLoadingList(false);
    }
  };

  const handleSyncInboxNow = async () => {
    if (selectedAccountId === null) return;
    setSyncingInbox(true);
    try {
      const res = await api.syncWorkspace(selectedAccountId);
      onNotify(
        `Live Gmail delta sync: ${res.processed} new replies (${res.auto_suppressed} suppressed, ${res.bounces} bounces)`
      );
      await loadThreads(selectedAccountId, null, true);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Live inbox sync failed", "error");
    } finally {
      setSyncingInbox(false);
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
    if (
      initialThread?.accountId &&
      initialThread?.threadId &&
      selectedAccountId === initialThread.accountId
    ) {
      void openThread(initialThread.accountId, initialThread.threadId, false);
      onClearInitialThread?.();
    }
  }, [initialThread, selectedAccountId]);

  useEffect(() => {
    if (!initialComposeTo || isSelectedOpsOnly || !composeAccount) return;
    setComposeAccountId(
      activeAccount && activeAccount.account_role !== "workspace_ops"
        ? activeAccount.id
        : sendableAccounts[0]?.id ?? null
    );
    setToEmail(initialComposeTo);
    setSubject("");
    setBodyText("");
    setReplyThreadId(null);
    setInReplyTo(null);
    setReferences(null);
    setIncludeUnsubscribe(false);
    setComposeVerifyRes(null);
    setClientRequestId(makeUuid());
    setComposeOpen(true);
    onClearComposeTo?.();
  }, [initialComposeTo, isSelectedOpsOnly, composeAccount]);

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
    setComposeVerifyRes(null);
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
    setComposeVerifyRes(null);
    setClientRequestId(makeUuid());
    setComposeOpen(true);
  };

  const handleVerifyComposeEmail = async () => {
    const trimmed = toEmail.trim();
    if (!trimmed || verifyingCompose) return;
    setVerifyingCompose(true);
    try {
      const res = await api.verifyEmailAddress(trimmed, true);
      setComposeVerifyRes(res);
      onNotify(`${res.email}: ${res.status} (${res.provider})`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Verification check failed", "error");
    } finally {
      setVerifyingCompose(false);
    }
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
      <Card padding={6} elevation="low">
        <EmptyState
          icon={<Inbox className="w-8 h-8" />}
          title="No Active Google Workspace Accounts"
          description="Connect a Gmail or Google Workspace account in Workspaces to read threads and compose emails."
          actions={
            <Button
              variant="primary"
              label="Go to Settings → Workspaces"
              onClick={() => onNavigate("settings?tile=workspaces")}
            />
          }
        />
      </Card>
    );
  }

  const accountOptions = accounts.map((a) => ({
    value: String(a.id),
    label: `${a.label} — ${a.email_address} (${a.account_role})`,
  }));

  const composeAccountOptions = sendableAccounts.map((a) => ({
    value: String(a.id),
    label: `${a.label} <${a.email_address}> — 24h: ${a.sent_last_24h}/${a.daily_cap}`,
  }));

  const mailboxActions = (
    <HStack gap={2} align="center" wrap="wrap">
      <Button
        variant="secondary"
        size="sm"
        isLoading={syncingInbox}
        isDisabled={syncingInbox || selectedAccountId === null}
        icon={<Inbox className="w-3.5 h-3.5" />}
        label={syncingInbox ? "Syncing..." : "Sync Inbox"}
        tooltip="Live Gmail delta sync (always live — exempt from 24h cooldown)"
        onClick={() => void handleSyncInboxNow()}
      />
      <Button
        variant="secondary"
        size="sm"
        icon={<RefreshCw className="w-3.5 h-3.5" />}
        label="Refresh"
        onClick={() =>
          selectedAccountId !== null && void loadThreads(selectedAccountId, null, true)
        }
      />
      <Button
        variant="primary"
        size="sm"
        isDisabled={isSelectedOpsOnly || sendableAccounts.length === 0}
        icon={<PenSquare className="w-3.5 h-3.5" />}
        label="Compose Email"
        onClick={openNewCompose}
      />
    </HStack>
  );

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        embedded ? undefined : (
          <LayoutHeader hasDivider>
            <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
              <VStack gap={0.5}>
                <Heading level={1}>Mailbox &amp; Manual Compose</Heading>
                <Text type="supporting" color="secondary">
                  Multi-account Gmail reader, CSP-sandboxed HTML viewer, and Sellbird-verified 1-to-1 compose
                </Text>
              </VStack>
              {mailboxActions}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={4}>
            {embedded && <HStack justify="end">{mailboxActions}</HStack>}
            <Card padding={4} elevation="low">
              <HStack justify="between" align="center" gap={3} wrap="wrap">
                <HStack gap={3} align="center" wrap="wrap">
                  <Selector
                    label="Mailbox Account"
                    isLabelHidden
                    size="sm"
                    width={300}
                    options={accountOptions}
                    value={selectedAccountId !== null ? String(selectedAccountId) : undefined}
                    onChange={(val) => setSelectedAccountId(Number(val))}
                  />

                  <TabList
                    value={folder}
                    onChange={(v) => setFolder(v as "inbox" | "sent" | "all")}
                    size="sm"
                  >
                    <Tab value="inbox" label="Inbox" />
                    <Tab value="sent" label="Sent" />
                    <Tab value="all" label="All Mail" />
                  </TabList>
                </HStack>

                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    setAppliedQuery(searchInput.trim());
                  }}
                >
                  <HStack gap={2} align="center">
                    <div style={{ width: 220 }}>
                      <TextInput
                        type="search"
                        size="sm"
                        label="Search Gmail"
                        isLabelHidden
                        value={searchInput}
                        onChange={(val) => setSearchInput(val)}
                        placeholder="Search Gmail (from:alice)"
                        startIcon={<Search className="w-3.5 h-3.5" />}
                        hasClear
                      />
                    </div>
                    <Button type="submit" variant="secondary" size="sm" label="Find" />
                  </HStack>
                </form>
              </HStack>
            </Card>

            {isSelectedOpsOnly && (
              <Banner
                status="warning"
                container="card"
                title={`Read-Only Account (${activeAccount?.label})`}
                description="Accounts with role workspace_ops can view emails but cannot send. Switch role to both or outreach to enable Compose & Reply."
                endContent={
                  <Button
                    variant="secondary"
                    size="sm"
                    label="Workspaces in Settings"
                    onClick={() => onNavigate("settings?tile=workspaces")}
                  />
                }
              />
            )}

            <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
              {/* Thread list */}
              <div className="lg:col-span-5">
                <Card padding={4} elevation="low">
                  <VStack gap={3}>
                    <HStack justify="between" align="center">
                      <Heading level={3}>Conversations</Heading>
                      <Badge variant="neutral" label={`${threads.length} loaded`} />
                    </HStack>
                    <Divider />
                    <div className="space-y-2 max-h-[65vh] overflow-y-auto pr-1">
                      {threads.map((t) => {
                        const isSelected = selectedThreadId === t.id;
                        return (
                          <ClickableCard
                            key={t.id}
                            label={`Open thread ${t.subject || "(no subject)"}`}
                            padding={3}
                            variant={isSelected ? "muted" : "default"}
                            elevation={isSelected ? "med" : "none"}
                            onClick={() =>
                              selectedAccountId !== null && void openThread(selectedAccountId, t.id)
                            }
                          >
                            <VStack gap={1}>
                              <HStack justify="between" align="center" gap={2}>
                                <HStack gap={1.5} align="center">
                                  {t.is_unread && <StatusDot variant="accent" label="Unread" />}
                                  <Text type={t.is_unread ? "label" : "body"} maxLines={1}>
                                    {folder === "sent"
                                      ? `To: ${t.to || "(unknown)"}`
                                      : t.from || "(unknown)"}
                                  </Text>
                                </HStack>
                                <Text type="supporting" color="secondary" hasTabularNumbers>
                                  {t.message_count > 1 ? `(${t.message_count}) ` : ""}
                                  {t.date.slice(0, 16)}
                                </Text>
                              </HStack>
                              <Text type={t.is_unread ? "label" : "body"} maxLines={1}>
                                {t.subject || "(no subject)"}
                              </Text>
                              <Text type="supporting" color="secondary" maxLines={2}>
                                {t.snippet}
                              </Text>
                            </VStack>
                          </ClickableCard>
                        );
                      })}
                      {threads.length === 0 && !loadingList && (
                        <EmptyState
                          title={`No threads found in ${folder}`}
                          isCompact
                        />
                      )}
                      {nextPageToken && selectedAccountId !== null && (
                        <Button
                          variant="secondary"
                          size="sm"
                          width="100%"
                          isLoading={loadingList}
                          isDisabled={loadingList}
                          label="Load Older Threads"
                          onClick={() => void loadThreads(selectedAccountId, nextPageToken)}
                        />
                      )}
                    </div>
                  </VStack>
                </Card>
              </div>

              {/* Message reader */}
              <div className="lg:col-span-7">
                {loadingThread ? (
                  <Card padding={6} elevation="low">
                    <LoadingState text="Loading thread..." />
                  </Card>
                ) : threadDetail ? (
                  <Card padding={5} elevation="low">
                    <VStack gap={4}>
                      <HStack justify="between" align="start" gap={3} wrap="wrap">
                        <VStack gap={0.5}>
                          <Heading level={3}>{threadDetail.subject || "(no subject)"}</Heading>
                          <Text type="supporting" color="secondary">
                            Thread ID: {threadDetail.id} · {threadDetail.messages.length} message(s)
                          </Text>
                        </VStack>
                        <HStack gap={2} align="center">
                          {hasModifyScope && (
                            <Button
                              variant="secondary"
                              size="sm"
                              icon={
                                threadDetail.is_unread ? (
                                  <MailOpen className="w-3.5 h-3.5" />
                                ) : (
                                  <Mail className="w-3.5 h-3.5" />
                                )
                              }
                              label={threadDetail.is_unread ? "Mark Read" : "Mark Unread"}
                              onClick={() => void handleToggleUnread()}
                            />
                          )}
                          <Button
                            variant="primary"
                            size="sm"
                            isDisabled={isSelectedOpsOnly}
                            icon={<Reply className="w-3.5 h-3.5" />}
                            label="Reply"
                            onClick={() => {
                              const lastMsg =
                                threadDetail.messages[threadDetail.messages.length - 1];
                              if (lastMsg) openReplyInThread(lastMsg);
                            }}
                          />
                        </HStack>
                      </HStack>

                      <Divider />

                      <VStack gap={3}>
                        {threadDetail.messages.map((m) => {
                          const hasHtml = Boolean(m.body_html);
                          const showHtml = htmlModeByMsg[m.id] ?? (hasHtml && !m.body_text);
                          const allowImg = allowImagesByMsg[m.id] ?? false;

                          return (
                            <Section key={m.id} variant="muted" padding={4}>
                              <VStack gap={2}>
                                <HStack justify="between" align="start" gap={2} wrap="wrap">
                                  <VStack gap={0}>
                                    <Text type="label">{m.from}</Text>
                                    <Text type="supporting" color="secondary">
                                      To: {m.to}
                                    </Text>
                                    {m.cc && (
                                      <Text type="supporting" color="secondary">
                                        Cc: {m.cc}
                                      </Text>
                                    )}
                                  </VStack>
                                  <HStack gap={2} align="center" wrap="wrap">
                                    <Text type="supporting" color="secondary" hasTabularNumbers>
                                      {m.date}
                                    </Text>
                                    {hasHtml && (
                                      <Button
                                        variant="secondary"
                                        size="sm"
                                        label={showHtml ? "View Text" : "View HTML"}
                                        onClick={() =>
                                          setHtmlModeByMsg((prev) => ({
                                            ...prev,
                                            [m.id]: !showHtml,
                                          }))
                                        }
                                      />
                                    )}
                                    <Button
                                      variant="secondary"
                                      size="sm"
                                      isDisabled={isSelectedOpsOnly}
                                      label="Reply"
                                      onClick={() => openReplyInThread(m)}
                                    />
                                  </HStack>
                                </HStack>

                                {m.attachments.length > 0 && (
                                  <HStack gap={1.5} wrap="wrap">
                                    {m.attachments.map((att, idx) => (
                                      <Badge
                                        key={`${m.id}-att-${idx}`}
                                        variant="neutral"
                                        label={`${att.filename} (${formatBytes(att.size)})`}
                                      />
                                    ))}
                                  </HStack>
                                )}

                                {m.body_truncated && (
                                  <Banner
                                    status="warning"
                                    container="card"
                                    title="Message body exceeded 256 KiB preview cap and was truncated."
                                  />
                                )}

                                {showHtml && m.body_html ? (
                                  <VStack gap={2}>
                                    {!allowImg && (
                                      <Banner
                                        status="info"
                                        container="card"
                                        title="External images blocked to prevent tracking pixels."
                                        endContent={
                                          <Button
                                            variant="secondary"
                                            size="sm"
                                            icon={<Eye className="w-3.5 h-3.5" />}
                                            label="Load external images"
                                            onClick={() =>
                                              setAllowImagesByMsg((prev) => ({
                                                ...prev,
                                                [m.id]: true,
                                              }))
                                            }
                                          />
                                        }
                                      />
                                    )}
                                    <iframe
                                      title={`msg-${m.id}`}
                                      sandbox="allow-popups allow-popups-to-escape-sandbox"
                                      srcDoc={buildSafeSrcDoc(m.body_html, allowImg)}
                                      style={{
                                        width: "100%",
                                        minHeight: 260,
                                        backgroundColor: "#ffffff",
                                        borderRadius: "var(--radius-element, 8px)",
                                        border: "1px solid var(--color-border-subtle, #e4e4e7)",
                                      }}
                                    />
                                  </VStack>
                                ) : (
                                  <Section variant="section" padding={3}>
                                    <pre className="text-xs whitespace-pre-wrap font-sans m-0">
                                      {m.body_text || m.snippet || "(empty message)"}
                                    </pre>
                                  </Section>
                                )}
                              </VStack>
                            </Section>
                          );
                        })}
                      </VStack>
                    </VStack>
                  </Card>
                ) : (
                  <Card padding={6} elevation="low">
                    <EmptyState
                      icon={<Paperclip className="w-7 h-7" />}
                      title="No Thread Selected"
                      description="Select a conversation on the left to read messages, or click Compose Email."
                      isCompact
                    />
                  </Card>
                )}
              </div>
            </div>
          </VStack>

          {/* Compose / Reply Modal Dialog */}
          <Dialog
            isOpen={composeOpen}
            onOpenChange={setComposeOpen}
            width={660}
            maxHeight="90dvh"
            purpose="form"
            padding={0}
          >
            <form onSubmit={(e) => void handleSendManual(e)}>
              <Layout
                height="auto"
                header={
                  <DialogHeader
                    title={replyThreadId ? "Reply in Gmail Thread" : "Compose Manual Email"}
                    subtitle="Direct 1-to-1 dispatch with pre-send Sellbird deliverability check"
                    onOpenChange={setComposeOpen}
                    hasDivider
                  />
                }
                content={
                  <LayoutContent padding={4}>
                    <FormLayout>
                      <Selector
                        label="From Account"
                        isDisabled={Boolean(replyThreadId)}
                        options={composeAccountOptions}
                        value={composeAccountId !== null ? String(composeAccountId) : undefined}
                        onChange={(val) => setComposeAccountId(Number(val))}
                      />

                      <VStack gap={1.5}>
                        <HStack gap={2} align="end">
                          <div style={{ flex: 1 }}>
                            <TextInput
                              type="email"
                              label="To"
                              isRequired
                              placeholder="recipient@example.com"
                              value={toEmail}
                              onChange={(val) => {
                                setToEmail(val);
                                setComposeVerifyRes(null);
                              }}
                            />
                          </div>
                          {!replyThreadId && (
                            <Button
                              variant="secondary"
                              isLoading={verifyingCompose}
                              isDisabled={!toEmail.trim() || verifyingCompose}
                              icon={<ShieldCheck className="w-3.5 h-3.5" />}
                              label={verifyingCompose ? "Checking..." : "Verify Email"}
                              onClick={() => void handleVerifyComposeEmail()}
                            />
                          )}
                        </HStack>

                        {composeVerifyRes && (
                          <HStack gap={2} align="center" wrap="wrap">
                            <StatusBadge status={composeVerifyRes.status} />
                            <Text type="supporting" color="secondary">
                              {composeVerifyRes.provider}
                              {composeVerifyRes.mx_provider
                                ? ` · MX: ${composeVerifyRes.mx_provider}`
                                : ""}
                              {composeVerifyRes.detail ? ` — ${composeVerifyRes.detail}` : ""}
                            </Text>
                          </HStack>
                        )}

                        {!replyThreadId && (
                          <Text type="supporting" color="secondary">
                            Cold manual sends enforce verified deliverable status; thread replies
                            remain exempt.
                          </Text>
                        )}
                      </VStack>

                      <TextInput
                        label="Subject"
                        isRequired
                        placeholder="Subject line"
                        value={subject}
                        onChange={(val) => setSubject(val)}
                      />

                      <TextArea
                        label="Message"
                        isRequired
                        rows={8}
                        placeholder="Write your message..."
                        value={bodyText}
                        onChange={(val) => setBodyText(val)}
                      />

                      <CheckboxInput
                        label="Attach RFC 8058 outreach List-Unsubscribe header & footer (leave unchecked for 1-to-1 emails)"
                        value={includeUnsubscribe}
                        onChange={(checked) => setIncludeUnsubscribe(checked)}
                      />
                    </FormLayout>
                  </LayoutContent>
                }
                footer={
                  <LayoutFooter hasDivider>
                    <HStack justify="end" gap={2}>
                      <Button
                        variant="secondary"
                        label="Cancel"
                        onClick={() => setComposeOpen(false)}
                      />
                      <Button
                        type="submit"
                        variant="primary"
                        isLoading={sending}
                        isDisabled={sending || !composeAccount}
                        icon={<Send className="w-3.5 h-3.5" />}
                        label={sending ? "Sending..." : "Send Email"}
                      />
                    </HStack>
                  </LayoutFooter>
                }
              />
            </form>
          </Dialog>
        </LayoutContent>
      }
    />
  );
}
