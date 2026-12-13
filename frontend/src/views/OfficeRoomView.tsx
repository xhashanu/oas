import { useCallback, useEffect, useState } from "react";
import { Bot, Brain, CheckCheck, FileText, Play, RefreshCw, RotateCcw, Send, Trash2, TrendingUp, Users } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { CodeBlock } from "@astryxdesign/core/CodeBlock";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { List, ListItem } from "@astryxdesign/core/List";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  AgentMeetingDetail,
  AgentMemoryItem,
  AgentProfileItem,
  AgentTaskCycleItem,
  api,
  OfficeBriefReport,
  OfficeBriefReportLogItem,
  OfficeRoomStateResponse,
} from "../api/client";
import { AgentSoulModal } from "../components/AgentSoulModal";
import { formatTime, LoadingState } from "../components/ui";

const STATUS_BADGE_VARIANT: Record<string, "neutral" | "info" | "success" | "warning" | "error"> = {
  idle: "neutral",
  thinking: "info",
  working: "success",
  in_meeting: "warning",
  waiting_human: "warning",
  error: "error",
};

type OfficeSubtab = "scorecard" | "meetings" | "context" | "memory" | "tasks";

const VERDICT_BADGE_VARIANT: Record<string, "neutral" | "info" | "success" | "warning" | "error"> = {
  pending: "info",
  keep: "success",
  iterate: "warning",
  rollback: "error",
  escalate_human_browser: "warning",
  discard_target: "neutral",
};

function safeFormatJson(raw: string | null | undefined): string {
  if (!raw) return "—";
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
}

export function OfficeRoomView({
  onNotify,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [state, setState] = useState<OfficeRoomStateResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedAgent, setSelectedAgent] = useState<AgentProfileItem | null>(null);
  const [soulModalOpen, setSoulModalOpen] = useState(false);
  const [subtab, setSubtab] = useState<OfficeSubtab>("scorecard");
  const [cycleChannelFilter, setCycleChannelFilter] = useState<string>("all");
  const [cycleVerdictFilter, setCycleVerdictFilter] = useState<string>("all");
  const [selectedCycle, setSelectedCycle] = useState<AgentTaskCycleItem | null>(null);
  const [evaluatingLoops, setEvaluatingLoops] = useState(false);
  const [rollingBackId, setRollingBackId] = useState<number | null>(null);
  const [sendingBrief, setSendingBrief] = useState(false);
  const [loggingReport, setLoggingReport] = useState(false);
  const [reconcilingErrors, setReconcilingErrors] = useState(false);
  const [reportNote, setReportNote] = useState("");
  const [sendReportTelegram, setSendReportTelegram] = useState(false);
  const [showFullReportMd, setShowFullReportMd] = useState(false);
  const [selectedLoggedReport, setSelectedLoggedReport] = useState<OfficeBriefReportLogItem | null>(null);

  const [meetingTopic, setMeetingTopic] = useState("");
  const [activeMeeting, setActiveMeeting] = useState<AgentMeetingDetail | null>(null);
  const [convening, setConvening] = useState(false);
  const [ticking, setTicking] = useState(false);

  const [memoryQuery, setMemoryQuery] = useState("");
  const [memories, setMemories] = useState<AgentMemoryItem[]>([]);
  const [newMemoryText, setNewMemoryText] = useState("");
  const [newMemoryDomain, setNewMemoryDomain] = useState("");

  const loadOffice = useCallback(async () => {
    try {
      const res = await api.getOfficeState();
      setState(res);
      if (res.meetings.length > 0 && !activeMeeting) {
        const detail = await api.getMeetingDetail(res.meetings[0].id);
        setActiveMeeting(detail.meeting);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load Office Room", "error");
    } finally {
      setLoading(false);
    }
  }, [activeMeeting, onNotify]);

  const loadMemories = useCallback(async (q = "") => {
    try {
      const res = await api.searchAgentMemory({ q, limit: 25 });
      setMemories(res.items);
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    void loadOffice();
    void loadMemories();
    const timer = window.setInterval(() => {
      void loadOffice();
    }, 8000);
    return () => window.clearInterval(timer);
  }, [loadOffice, loadMemories]);

  async function handleAtlasTick() {
    setTicking(true);
    try {
      const res = await api.triggerOrchestratorTick(true);
      onNotify(`Atlas evaluated state (${String(res.status ?? "ok")})`);
      await loadOffice();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Atlas tick failed", "error");
    } finally {
      setTicking(false);
    }
  }

  async function handleCallMeeting() {
    const topic = meetingTopic.trim() || "Authority & Backlink Growth Strategy Sync";
    setConvening(true);
    try {
      const res = await api.conveneMeeting({
        topic,
        participants: ["atlas", "scout", "sage", "sentinel"],
      });
      setActiveMeeting(res.meeting);
      setMeetingTopic("");
      onNotify(`Meeting #${res.meeting.id} completed`);
      await loadOffice();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Meeting failed", "error");
    } finally {
      setConvening(false);
    }
  }

  async function handleIngestMemory() {
    if (!newMemoryText.trim()) return;
    try {
      await api.ingestAgentMemory({
        memory_type: "playbook",
        content_text: newMemoryText.trim(),
        domain: newMemoryDomain.trim() || undefined,
        importance: 10,
      });
      setNewMemoryText("");
      setNewMemoryDomain("");
      onNotify("Pinned playbook memory to RAG");
      await loadMemories(memoryQuery);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save memory", "error");
    }
  }

  async function handleDeleteMemory(id: number) {
    try {
      await api.deleteAgentMemory(id);
      onNotify("Deleted memory chunk");
      await loadMemories(memoryQuery);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Delete failed", "error");
    }
  }

  async function handleEvaluateCycles() {
    setEvaluatingLoops(true);
    try {
      const res = await api.evaluateAgentCycles(30);
      onNotify(`Evaluated ${String(res.due_count ?? 0)} due cycle(s)`);
      await loadOffice();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Cycle evaluation failed", "error");
    } finally {
      setEvaluatingLoops(false);
    }
  }

  async function handleForceRollback(cycleId: number) {
    setRollingBackId(cycleId);
    try {
      await api.rollbackAgentCycle(cycleId);
      onNotify(`Cycle #${cycleId} rolled back to baseline snapshot`);
      setSelectedCycle(null);
      await loadOffice();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Rollback failed", "error");
    } finally {
      setRollingBackId(null);
    }
  }

  async function handleSendCeoBrief() {
    setSendingBrief(true);
    try {
      const res = await api.triggerDailyCeoBrief(true);
      onNotify(
        res.telegram_sent
          ? "Sent Daily Growth CEO Brief to Telegram"
          : "Generated Growth CEO Brief (Telegram disabled in env)"
      );
      await loadOffice();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to generate CEO brief", "error");
    } finally {
      setSendingBrief(false);
    }
  }

  async function handleLogReport() {
    setLoggingReport(true);
    try {
      const trimmedNote = reportNote.trim();
      const res = await api.logOfficeReport({
        note: trimmedNote || undefined,
        send_telegram: sendReportTelegram,
        capture_snapshot: true,
      });
      setState((prev) => (prev ? { ...prev, brief_report: res.brief_report } : prev));
      setReportNote("");
      const extras = [
        res.snapshot_saved ? "snapshot saved" : null,
        res.telegram_sent ? "Telegram sent" : null,
      ].filter(Boolean);
      onNotify(
        extras.length > 0
          ? `Logged Office Brief Report (${extras.join(", ")})`
          : "Logged Office Brief Report"
      );
      await loadOffice();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to log brief report", "error");
    } finally {
      setLoggingReport(false);
    }
  }

  async function handleReconcileErrors() {
    setReconcilingErrors(true);
    try {
      const res = await api.reconcileJobs({
        include_all_failed_jobs: true,
        acknowledge_tasks: true,
      });
      onNotify(
        `Reconciled ${res.summary.jobs_cleared} job(s), ${res.summary.drafts_reconciled} draft(s), ${res.summary.backlinks_reconciled} backlink(s), ${res.summary.tasks_acknowledged} task(s)`
      );
      await loadOffice();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Reconciliation failed", "error");
    } finally {
      setReconcilingErrors(false);
    }
  }

  if (loading && !state) {
    return <LoadingState text="Loading OAS Office Room..." />;
  }

  const ceoPace = state?.ceo_pace ?? null;
  const mauTarget = Math.max(1, ceoPace?.target_mau ?? 100000);
  const mauCurrent = ceoPace?.current_mau ?? 0;
  const mauPct = Math.min(100, Math.round((mauCurrent / mauTarget) * 100));

  const usageGlobal = state?.usage.global;
  const budgetTokens = state?.usage.daily_token_budget ?? 500000;
  const pctUsed = Math.min(
    100,
    Math.round(((usageGlobal?.total_tokens ?? 0) / Math.max(1, budgetTokens)) * 100)
  );

  const failedTasks = (state?.tasks ?? []).filter((t) => t.status === "failed");
  const fallbackBriefReport: OfficeBriefReport = {
    generated_at: new Date().toISOString(),
    headline: `MAU ${mauCurrent.toLocaleString()}/${mauTarget.toLocaleString()} · ${(state?.agents ?? []).length} agents · ${failedTasks.length} task errors`,
    summary_text: [
      `MAU (28d): ${mauCurrent.toLocaleString()} / ${mauTarget.toLocaleString()}`,
      `Agents: ${(state?.agents ?? []).length} configured`,
      `Tasks: ${(state?.tasks ?? []).length} recent (${failedTasks.length} failed)`,
      `Tokens Today: ${(usageGlobal?.total_tokens ?? 0).toLocaleString()} / ${budgetTokens.toLocaleString()} ($${(usageGlobal?.est_cost_usd ?? 0).toFixed(3)})`,
    ].join("\n"),
    markdown: `# Office Room Brief Report\n\n- **MAU (28d):** ${mauCurrent.toLocaleString()} / ${mauTarget.toLocaleString()}\n- **Tasks:** ${(state?.tasks ?? []).length} recent (${failedTasks.length} failed)`,
    priority_shift: ceoPace?.recommended_priority_shift ?? "Review agent queues and run Atlas Tick",
    priorities: [ceoPace?.recommended_priority_shift ?? "Review agent queues and run Atlas Tick"],
    metrics: {
      mau_28d: mauCurrent,
      target_mau: mauTarget,
      mau_7d_delta_pct: ceoPace?.mau_7d_delta_pct ?? null,
      days_remaining: ceoPace?.days_remaining ?? 0,
      daily_pace_gap_to_100k: ceoPace?.daily_pace_gap_to_100k ?? 0,
      gsc_clicks_7d: 0,
      ga4_sessions_7d: 0,
      verified_live_backlinks: 0,
      onpage_keeps: state?.cycle_scorecard?.by_channel.onpage_seo?.keep ?? 0,
      onpage_rollbacks: state?.cycle_scorecard?.by_channel.onpage_seo?.rollback ?? 0,
      total_cycles: state?.cycle_scorecard?.total_cycles ?? 0,
      emails_sent_7d: 0,
      replies_received_7d: 0,
      links_won_7d: 0,
      bounce_rate_7d: 0,
      usd_spent_today: usageGlobal?.est_cost_usd ?? 0,
      usd_daily_cap: state?.usage.daily_usd_cap ?? 2,
      tokens_used_today: usageGlobal?.total_tokens ?? 0,
      pending_human_verifications: 0,
      pending_approvals: 0,
      active_agents_count: (state?.agents ?? []).filter((a) => a.status !== "idle").length,
      total_agents_count: (state?.agents ?? []).length,
      completed_tasks_count: (state?.tasks ?? []).filter((t) => t.status === "completed").length,
      running_tasks_count: (state?.tasks ?? []).filter((t) => t.status === "running").length,
      queued_tasks_count: (state?.tasks ?? []).filter((t) => t.status === "queued").length,
      failed_tasks_count: failedTasks.length,
      failed_jobs_count: 0,
    },
    recent_task_errors: failedTasks.slice(0, 5).map((t) => ({
      id: t.id,
      agent_slug: t.assigned_agent_slug,
      title: t.title,
      error_message: t.error_message || "Task failed",
      created_at: t.created_at,
    })),
    recent_job_errors: [],
    latest_logged_report: null,
    report_logs: [],
  };
  const briefReport = state?.brief_report ?? fallbackBriefReport;
  const totalErrorCount =
    briefReport.metrics.failed_tasks_count + briefReport.metrics.failed_jobs_count;

  return (
    <>
      <Layout
        height="auto"
        padding={0}
        header={
          <LayoutHeader hasDivider>
            <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
              <VStack gap={0.5}>
                <Heading level={1}>Office Room</Heading>
                <Text type="supporting" color="secondary">
                  Live autonomous employee workstations, connected shared context, meetings, and SQLite RAG memory
                </Text>
              </VStack>
              <HStack gap={2} align="center" wrap="wrap">
                <Badge
                  label={`Tokens Today: ${(usageGlobal?.total_tokens ?? 0).toLocaleString()} / ${budgetTokens.toLocaleString()} ($${(usageGlobal?.est_cost_usd ?? 0).toFixed(3)})`}
                  variant={pctUsed >= 80 ? "warning" : "info"}
                />
                <Button
                  label={ticking ? "Running Atlas..." : "Run Atlas Tick"}
                  icon={<Icon icon={Play} size="xsm" />}
                  variant="primary"
                  size="sm"
                  isDisabled={ticking}
                  onClick={() => void handleAtlasTick()}
                />
                <Button
                  label={loggingReport ? "Logging..." : "Log & Report"}
                  icon={<Icon icon={FileText} size="xsm" />}
                  variant="secondary"
                  size="sm"
                  isDisabled={loggingReport}
                  onClick={() => void handleLogReport()}
                />
                <Button
                  label="Refresh"
                  icon={<Icon icon={RefreshCw} size="xsm" />}
                  variant="secondary"
                  size="sm"
                  onClick={() => void loadOffice()}
                />
              </HStack>
            </HStack>
          </LayoutHeader>
        }
        content={
          <LayoutContent padding={0}>
            <VStack gap={5}>
              <Card>
                <VStack gap={3}>
                  <HStack justify="between" align="center" width="100%" wrap="wrap" gap={2}>
                    <HStack gap={2} align="center" wrap="wrap">
                      <Icon icon={FileText} size="sm" />
                      <Heading level={3}>Office Brief Report</Heading>
                      <Badge
                        label={
                          briefReport.report_logs.length > 0
                            ? `${briefReport.report_logs.length} Logged`
                            : "Live Brief"
                        }
                        variant="info"
                      />
                      {totalErrorCount > 0 && (
                        <Badge label={`${totalErrorCount} Errors`} variant="error" />
                      )}
                    </HStack>
                    <HStack gap={2} align="center" wrap="wrap">
                      <Text type="supporting" color="secondary">
                        {briefReport.latest_logged_report
                          ? `Last logged: ${formatTime(briefReport.latest_logged_report.logged_at)}`
                          : `Updated: ${formatTime(briefReport.generated_at)}`}
                      </Text>
                      <Button
                        label={showFullReportMd ? "Compact Brief" : "Full Report"}
                        size="sm"
                        variant="ghost"
                        onClick={() => setShowFullReportMd((v) => !v)}
                      />
                      {totalErrorCount > 0 && (
                        <Button
                          label={reconcilingErrors ? "Reconciling..." : "Reconcile & Clear Errors"}
                          icon={<Icon icon={CheckCheck} size="xsm" />}
                          size="sm"
                          variant="secondary"
                          isDisabled={reconcilingErrors}
                          onClick={() => void handleReconcileErrors()}
                        />
                      )}
                      <Button
                        label={loggingReport ? "Logging..." : "Log & Report"}
                        icon={<Icon icon={FileText} size="xsm" />}
                        size="sm"
                        variant="primary"
                        isDisabled={loggingReport}
                        onClick={() => void handleLogReport()}
                      />
                    </HStack>
                  </HStack>

                  {totalErrorCount > 0 && (
                    <Banner
                      status="error"
                      container="section"
                      title={`${totalErrorCount} Task / Job Error(s) Detected`}
                      description={
                        briefReport.recent_task_errors[0]?.error_message ??
                        briefReport.recent_job_errors[0]?.error_message ??
                        "Inspect Delegated Tasks or Jobs for full error details."
                      }
                    />
                  )}
                  {(briefReport.metrics.alerts?.length ?? 0) > 0 && (
                    <Banner
                      status="warning"
                      container="section"
                      title="Operational Configuration & Safeguard Alerts"
                      description={briefReport.metrics.alerts?.join(" · ")}
                    />
                  )}

                  <Grid columns={{ minWidth: 165, max: 4 }} gap={2}>
                    <Section variant="muted" padding={3}>
                      <VStack gap={0.5}>
                        <Text type="supporting" color="secondary">MAU &amp; Traffic (7d)</Text>
                        <Text size="sm" weight="semibold">
                          {briefReport.metrics.mau_28d.toLocaleString()} / {briefReport.metrics.target_mau.toLocaleString()}
                        </Text>
                        <Text type="supporting" color="secondary">
                          {briefReport.metrics.gsc_clicks_7d.toLocaleString()} clicks · {briefReport.metrics.ga4_sessions_7d.toLocaleString()} sessions
                        </Text>
                      </VStack>
                    </Section>
                    <Section variant="muted" padding={3}>
                      <VStack gap={0.5}>
                        <Text type="supporting" color="secondary">Authority &amp; Outreach</Text>
                        <Text size="sm" weight="semibold">
                          {briefReport.metrics.verified_live_backlinks} live links · {briefReport.metrics.links_won_7d} won
                        </Text>
                        <Text type="supporting" color="secondary">
                          {briefReport.metrics.emails_sent_7d} sent ·{" "}
                          {briefReport.metrics.pending_human_browser !== undefined
                            ? `${briefReport.metrics.pending_human_browser} browser / ${briefReport.metrics.pending_human_manual ?? 0} manual`
                            : `${briefReport.metrics.pending_human_verifications} human gate`}
                        </Text>
                      </VStack>
                    </Section>
                    <Section variant="muted" padding={3}>
                      <VStack gap={0.5}>
                        <Text type="supporting" color="secondary">Tasks &amp; Closed Loops</Text>
                        <Text size="sm" weight="semibold">
                          {briefReport.metrics.completed_tasks_count} done · {briefReport.metrics.failed_tasks_count} failed
                        </Text>
                        <Text type="supporting" color="secondary">
                          {briefReport.metrics.total_cycles} cycles · {briefReport.metrics.running_tasks_count} running · {briefReport.metrics.queued_tasks_count} queued
                        </Text>
                      </VStack>
                    </Section>
                    <Section variant="muted" padding={3}>
                      <VStack gap={0.5}>
                        <Text type="supporting" color="secondary">LLM Budget Today</Text>
                        <Text size="sm" weight="semibold">
                          ${briefReport.metrics.usd_spent_today.toFixed(3)} / ${briefReport.metrics.usd_daily_cap.toFixed(2)}
                        </Text>
                        <Text type="supporting" color="secondary">
                          {briefReport.metrics.tokens_used_today.toLocaleString()} tokens
                        </Text>
                      </VStack>
                    </Section>
                  </Grid>

                  <CodeBlock
                    title={showFullReportMd ? "Full Office Brief Report (Markdown)" : "Executive Brief Summary"}
                    language={showFullReportMd ? "markdown" : "plaintext"}
                    code={showFullReportMd ? briefReport.markdown : briefReport.summary_text}
                    hasCopyButton
                    isWrapped
                    width="100%"
                    maxHeight={260}
                    container="section"
                  />

                  <HStack gap={3} align="end" wrap="wrap">
                    <TextInput
                      label="Manual Log Note (optional)"
                      placeholder="e.g. Verified backlinks, reviewed task errors, forced snapshot..."
                      value={reportNote}
                      onChange={setReportNote}
                      width="100%"
                    />
                    <CheckboxInput
                      label="Send to Telegram"
                      value={sendReportTelegram}
                      onChange={setSendReportTelegram}
                    />
                    <Button
                      label={loggingReport ? "Logging Report..." : "Log & Report Now"}
                      icon={<Icon icon={FileText} size="xsm" />}
                      variant="primary"
                      size="sm"
                      isDisabled={loggingReport}
                      onClick={() => void handleLogReport()}
                    />
                  </HStack>

                  {briefReport.report_logs.length > 0 && (
                    <>
                      <Divider />
                      <VStack gap={2}>
                        <Heading level={4}>Recent Logged Reports</Heading>
                        <Table aria-label="Logged Office Brief Reports" density="compact" dividers="rows">
                          <TableHeader>
                            <TableRow isHeaderRow>
                              <TableHeaderCell>Logged At</TableHeaderCell>
                              <TableHeaderCell>By</TableHeaderCell>
                              <TableHeaderCell>Summary / Note</TableHeaderCell>
                              <TableHeaderCell>Action</TableHeaderCell>
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {briefReport.report_logs.slice(0, 5).map((entry) => (
                              <TableRow key={entry.id}>
                                <TableCell>
                                  <Text size="sm" hasTabularNumbers>
                                    {formatTime(entry.logged_at)}
                                  </Text>
                                </TableCell>
                                <TableCell>
                                  <Badge label={entry.author} variant="neutral" />
                                </TableCell>
                                <TableCell>
                                  <VStack gap={0.5}>
                                    <Text size="sm" weight="semibold">{entry.headline}</Text>
                                    {entry.note && (
                                      <Text type="supporting" color="secondary">
                                        Note: {entry.note}
                                      </Text>
                                    )}
                                  </VStack>
                                </TableCell>
                                <TableCell>
                                  <Button
                                    label="View"
                                    size="sm"
                                    variant="secondary"
                                    onClick={() => setSelectedLoggedReport(entry)}
                                  />
                                </TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      </VStack>
                    </>
                  )}
                </VStack>
              </Card>

              {ceoPace && (
                <Card>
                  <VStack gap={3}>
                    <HStack justify="between" align="center" width="100%" wrap="wrap" gap={2}>
                      <HStack gap={2} align="center" wrap="wrap">
                        <Icon icon={TrendingUp} size="sm" />
                        <Heading level={4}>
                          Growth CEO Sprint — 100k MAU ({ceoPace.week_phase.replaceAll("_", " ")})
                        </Heading>
                        <Badge
                          label={`${mauCurrent.toLocaleString()} / ${mauTarget.toLocaleString()} MAU (${mauPct}%)`}
                          variant={mauPct >= 80 ? "success" : "info"}
                        />
                        {ceoPace.mau_7d_delta_pct !== null && (
                          <Badge
                            label={`7d Delta: ${ceoPace.mau_7d_delta_pct >= 0 ? "+" : ""}${ceoPace.mau_7d_delta_pct}%`}
                            variant={ceoPace.mau_7d_delta_pct >= 0 ? "success" : "warning"}
                          />
                        )}
                      </HStack>
                      <HStack gap={2} align="center">
                        <Badge
                          label={
                            ceoPace.sprint_expired
                              ? "Sprint window ended"
                              : `${ceoPace.days_remaining}d left · Need +${ceoPace.daily_pace_gap_to_100k.toLocaleString()}/day`
                          }
                          variant={ceoPace.sprint_expired ? "warning" : "neutral"}
                        />
                        <Button
                          label={sendingBrief ? "Sending..." : "Send CEO Brief"}
                          icon={<Icon icon={Send} size="xsm" />}
                          size="sm"
                          variant="secondary"
                          isDisabled={sendingBrief}
                          onClick={() => void handleSendCeoBrief()}
                        />
                      </HStack>
                    </HStack>
                    <ProgressBar
                      label={`GA4 28d Active Users (${ceoPace.mau_source}): ${mauCurrent.toLocaleString()} / ${mauTarget.toLocaleString()}`}
                      value={mauPct}
                    />
                    <HStack justify="between" width="100%" wrap="wrap" gap={2}>
                      <Text size="sm" color="secondary">
                        Priority #1: {ceoPace.recommended_priority_shift}
                      </Text>
                      <Text size="sm" color="secondary">
                        Top Gainers: {ceoPace.top_5_gaining_urls.length} · Striking Distance: {ceoPace.top_5_striking_distance_urls.length}
                      </Text>
                    </HStack>
                  </VStack>
                </Card>
              )}

              <Card>
                <VStack gap={2}>
                  <HStack justify="between" width="100%">
                    <Text size="sm" weight="semibold">
                      Daily LLM Budget Guardrail ({pctUsed}%)
                    </Text>
                    <Text type="supporting" color="secondary">
                      {state?.usage.llm_configured
                        ? "LLM Gateway Active"
                        : "Deterministic Fallback Mode (LLM key not set)"}
                    </Text>
                  </HStack>
                  <ProgressBar
                    label={`${(usageGlobal?.total_tokens ?? 0).toLocaleString()} / ${budgetTokens.toLocaleString()} tokens`}
                    value={pctUsed}
                  />
                </VStack>
              </Card>

              <Grid columns={{ minWidth: 260, max: 3 }} gap={3}>
                {(state?.agents ?? []).map((agent) => {
                  const agentUsage = state?.usage.by_agent.find(
                    (u) => u.agent_slug === agent.slug
                  );
                  return (
                    <Card key={agent.slug}>
                      <VStack gap={2}>
                        <HStack justify="between" align="start" width="100%">
                          <HStack gap={2} align="center">
                            <Icon icon={Bot} size="sm" />
                            <VStack gap={0.5}>
                              <Heading level={4}>{agent.name}</Heading>
                              <Text type="supporting" color="secondary">
                                {agent.role_title}
                              </Text>
                            </VStack>
                          </HStack>
                          <Badge
                            label={agent.status.replace("_", " ")}
                            variant={STATUS_BADGE_VARIANT[agent.status] ?? "neutral"}
                          />
                        </HStack>
                        <Text size="sm" color="secondary">
                          {agent.current_activity || "Standing by on scoped tool queue."}
                        </Text>
                        <Divider />
                        <HStack justify="between" align="center" width="100%">
                          <Text type="supporting" color="secondary">
                            Today: {(agentUsage?.total_tokens ?? 0).toLocaleString()} tok
                          </Text>
                          <Button
                            label="Soul & Instructions"
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              setSelectedAgent(agent);
                              setSoulModalOpen(true);
                            }}
                          />
                        </HStack>
                      </VStack>
                    </Card>
                  );
                })}
              </Grid>

              <HStack gap={2} wrap="wrap">
                <Button
                  label="Closed-Loop Scorecard"
                  size="sm"
                  variant={subtab === "scorecard" ? "primary" : "secondary"}
                  onClick={() => setSubtab("scorecard")}
                />
                <Button
                  label="Meeting Room"
                  size="sm"
                  variant={subtab === "meetings" ? "primary" : "secondary"}
                  onClick={() => setSubtab("meetings")}
                />
                <Button
                  label="Shared Context Window"
                  size="sm"
                  variant={subtab === "context" ? "primary" : "secondary"}
                  onClick={() => setSubtab("context")}
                />
                <Button
                  label="Long-Term Memory (RAG)"
                  size="sm"
                  variant={subtab === "memory" ? "primary" : "secondary"}
                  onClick={() => setSubtab("memory")}
                />
                <Button
                  label="Delegated Tasks"
                  size="sm"
                  variant={subtab === "tasks" ? "primary" : "secondary"}
                  onClick={() => setSubtab("tasks")}
                />
                {failedTasks.length > 0 && (
                  <Badge label={`${failedTasks.length} failed`} variant="error" />
                )}
              </HStack>

              {subtab === "scorecard" && (
                <Card>
                  <VStack gap={4}>
                    <HStack justify="between" align="center" width="100%" wrap="wrap" gap={3}>
                      <VStack gap={0.5}>
                        <Heading level={3}>Closed-Loop Scorecard &amp; Cycle Inspector</Heading>
                        <Text type="supporting" color="secondary">
                          Assigned -&gt; Aimed -&gt; Gained -&gt; Drawback -&gt; Re-Evaluation (2-iteration cap + auto-rollback)
                        </Text>
                      </VStack>
                      <HStack gap={2} align="center" wrap="wrap">
                        <Selector
                          label="Channel"
                          options={[
                            { value: "all", label: "All Channels" },
                            { value: "onpage_seo", label: "On-Page SEO" },
                            { value: "offpage_seo", label: "Off-Page SEO" },
                          ]}
                          value={cycleChannelFilter}
                          onChange={setCycleChannelFilter}
                        />
                        <Selector
                          label="Verdict"
                          options={[
                            { value: "all", label: "All Verdicts" },
                            { value: "pending", label: "pending" },
                            { value: "keep", label: "keep" },
                            { value: "iterate", label: "iterate" },
                            { value: "rollback", label: "rollback" },
                            { value: "escalate_human_browser", label: "escalate_human_browser" },
                            { value: "discard_target", label: "discard_target" },
                          ]}
                          value={cycleVerdictFilter}
                          onChange={setCycleVerdictFilter}
                        />
                        <Button
                          label={evaluatingLoops ? "Evaluating..." : "Re-Evaluate Due Cycles"}
                          icon={<Icon icon={RefreshCw} size="xsm" />}
                          size="sm"
                          variant="primary"
                          isDisabled={evaluatingLoops}
                          onClick={() => void handleEvaluateCycles()}
                        />
                      </HStack>
                    </HStack>

                    {state?.cycle_scorecard && (
                      <Grid columns={{ minWidth: 220, max: 3 }} gap={3}>
                        <Card>
                          <VStack gap={1}>
                            <Text type="supporting" color="secondary">Total Tracked Cycles</Text>
                            <Heading level={3}>{state.cycle_scorecard.total_cycles}</Heading>
                          </VStack>
                        </Card>
                        <Card>
                          <VStack gap={1}>
                            <Text type="supporting" color="secondary">On-Page SEO (Keep / Rollback)</Text>
                            <Heading level={3}>
                              {state.cycle_scorecard.by_channel.onpage_seo?.keep ?? 0} /{" "}
                              {state.cycle_scorecard.by_channel.onpage_seo?.rollback ?? 0}
                            </Heading>
                          </VStack>
                        </Card>
                        <Card>
                          <VStack gap={1}>
                            <Text type="supporting" color="secondary">Off-Page SEO (Keep / Human Gate)</Text>
                            <Heading level={3}>
                              {state.cycle_scorecard.by_channel.offpage_seo?.keep ?? 0} /{" "}
                              {state.cycle_scorecard.by_channel.offpage_seo?.escalate_human_browser ?? 0}
                            </Heading>
                          </VStack>
                        </Card>
                      </Grid>
                    )}

                    <Divider />

                    {(() => {
                      const rows = (state?.cycles ?? []).filter((c) => {
                        if (cycleChannelFilter !== "all" && c.channel !== cycleChannelFilter) return false;
                        if (cycleVerdictFilter !== "all" && c.reevaluation_verdict !== cycleVerdictFilter) return false;
                        return true;
                      });
                      if (rows.length === 0) {
                        return (
                          <EmptyState
                            title="No closed-loop cycles yet"
                            description="Run Atlas Tick to create tracked Assigned -> Aimed -> Gained -> Re-Evaluation cycles."
                          />
                        );
                      }
                      return (
                        <Table aria-label="Closed-loop agent cycles">
                          <TableHeader>
                            <TableHeaderCell>Agent</TableHeaderCell>
                            <TableHeaderCell>Channel / Target</TableHeaderCell>
                            <TableHeaderCell>Iter</TableHeaderCell>
                            <TableHeaderCell>Phase</TableHeaderCell>
                            <TableHeaderCell>Verdict</TableHeaderCell>
                            <TableHeaderCell>Actions</TableHeaderCell>
                          </TableHeader>
                          <TableBody>
                            {rows.map((c) => (
                              <TableRow key={c.id}>
                                <TableCell>
                                  <Badge label={c.agent_slug} variant="info" />
                                </TableCell>
                                <TableCell>
                                  <VStack gap={0.5}>
                                    <Text size="sm" weight="semibold">
                                      {c.entity_type}: {c.entity_id}
                                    </Text>
                                    <Text type="supporting" color="secondary">
                                      {c.channel}
                                    </Text>
                                  </VStack>
                                </TableCell>
                                <TableCell>
                                  <Text size="sm">{c.iteration}/{c.max_iterations}</Text>
                                </TableCell>
                                <TableCell>
                                  <Badge label={c.reevaluation_phase} variant="neutral" />
                                </TableCell>
                                <TableCell>
                                  <Badge
                                    label={c.reevaluation_verdict}
                                    variant={VERDICT_BADGE_VARIANT[c.reevaluation_verdict] ?? "neutral"}
                                  />
                                </TableCell>
                                <TableCell>
                                  <HStack gap={1}>
                                    <Button
                                      label="Inspect"
                                      size="sm"
                                      variant="secondary"
                                      onClick={() => setSelectedCycle(c)}
                                    />
                                    {c.channel === "onpage_seo" && c.reevaluation_verdict !== "rollback" && (
                                      <Button
                                        label="Rollback"
                                        icon={<Icon icon={RotateCcw} size="xsm" />}
                                        size="sm"
                                        variant="destructive"
                                        isDisabled={rollingBackId === c.id}
                                        onClick={() => void handleForceRollback(c.id)}
                                      />
                                    )}
                                  </HStack>
                                </TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      );
                    })()}
                  </VStack>
                </Card>
              )}

              {subtab === "meetings" && (
                <Card>
                  <VStack gap={4}>
                    <HStack gap={2} align="end" wrap="wrap">
                      <TextInput
                        label="Convene Employee Meeting"
                        placeholder="Topic: e.g. Grow authority for top converter tools"
                        value={meetingTopic}
                        onChange={setMeetingTopic}
                      />
                      <Button
                        label={convening ? "In Session..." : "Call Meeting"}
                        icon={<Icon icon={Users} size="xsm" />}
                        variant="primary"
                        size="sm"
                        isDisabled={convening}
                        onClick={() => void handleCallMeeting()}
                      />
                    </HStack>
                    <Divider />
                    {activeMeeting ? (
                      <VStack gap={3}>
                        <HStack justify="between" width="100%">
                          <Heading level={4}>{activeMeeting.topic}</Heading>
                          <Badge label={activeMeeting.status} variant="info" />
                        </HStack>
                        <List hasDividers density="balanced" edge="flush">
                          {(activeMeeting.messages ?? []).map((m) => (
                            <ListItem
                              key={m.id}
                              align="first-line"
                              label={m.speaker_slug.replace(/[_-]+/g, " ")}
                              description={
                                <Text type="supporting" color="secondary" textWrap="pretty">
                                  {m.message_md}
                                </Text>
                              }
                            />
                          ))}
                        </List>
                      </VStack>
                    ) : (
                      <EmptyState
                        title="No meetings yet"
                        description="Call an employee meeting to discuss authority and web presence."
                      />
                    )}
                  </VStack>
                </Card>
              )}

              {subtab === "context" && (
                <Card>
                  <VStack gap={3}>
                    {(state?.shared_context ?? []).length === 0 ? (
                      <EmptyState
                        title="Shared Context Window empty"
                        description="Agents publish discoveries, funnel audits, and decisions here."
                      />
                    ) : (
                      (state?.shared_context ?? []).map((ctx) => (
                        <Card key={ctx.id}>
                          <HStack justify="between" align="start" width="100%">
                            <VStack gap={1}>
                              <HStack gap={1}>
                                <Badge label={ctx.category} variant="info" />
                                <Badge label={ctx.author_agent_slug} variant="neutral" />
                              </HStack>
                              <Text size="sm">{ctx.summary_text}</Text>
                            </VStack>
                            <Badge label={`Imp ${ctx.importance}`} variant="neutral" />
                          </HStack>
                        </Card>
                      ))
                    )}
                  </VStack>
                </Card>
              )}

              {subtab === "memory" && (
                <Card>
                  <VStack gap={4}>
                    <HStack gap={2} align="end" wrap="wrap">
                      <TextInput
                        label="Search RAG Memory (FTS5 + Cosine RRF)"
                        placeholder="Search domain, gotcha, or winning angle..."
                        value={memoryQuery}
                        onChange={setMemoryQuery}
                      />
                      <Button
                        label="Search"
                        icon={<Icon icon={Brain} size="xsm" />}
                        variant="secondary"
                        size="sm"
                        onClick={() => void loadMemories(memoryQuery)}
                      />
                    </HStack>
                    <HStack gap={2} align="end" wrap="wrap">
                      <TextInput
                        label="Pin Owner Playbook Memory"
                        placeholder="e.g. AlternativeTo requires <= 120 char tagline"
                        value={newMemoryText}
                        onChange={setNewMemoryText}
                      />
                      <TextInput
                        label="Domain (optional)"
                        placeholder="alternativeto.net"
                        value={newMemoryDomain}
                        onChange={setNewMemoryDomain}
                      />
                      <Button
                        label="Pin Memory"
                        variant="primary"
                        size="sm"
                        onClick={() => void handleIngestMemory()}
                      />
                    </HStack>
                    <Divider />
                    {memories.length === 0 ? (
                      <EmptyState
                        title="No memory chunks found"
                        description="Wins, domain gotchas, and meeting decisions appear here automatically."
                      />
                    ) : (
                      memories.map((mem) => (
                        <Card key={mem.id}>
                          <HStack justify="between" align="center" width="100%">
                            <VStack gap={1}>
                              <HStack gap={1}>
                                <Badge label={mem.memory_type} variant="info" />
                                {mem.domain ? <Badge label={mem.domain} variant="neutral" /> : null}
                                <Badge
                                  label={`Imp ${mem.importance}`}
                                  variant={mem.importance >= 9 ? "success" : "neutral"}
                                />
                              </HStack>
                              <Text size="sm">{mem.content_text}</Text>
                            </VStack>
                            <Button
                              label="Delete"
                              icon={<Icon icon={Trash2} size="xsm" />}
                              size="sm"
                              variant="ghost"
                              onClick={() => void handleDeleteMemory(mem.id)}
                            />
                          </HStack>
                        </Card>
                      ))
                    )}
                  </VStack>
                </Card>
              )}

              {subtab === "tasks" && (
                <Card>
                  <VStack gap={3}>
                    {(state?.tasks ?? []).length === 0 ? (
                      <EmptyState
                        title="No delegated tasks yet"
                        description="Run Atlas Tick or call a meeting to delegate work."
                      />
                    ) : (
                      (state?.tasks ?? []).map((t) => (
                        <Card key={t.id}>
                          <VStack gap={2}>
                            <HStack justify="between" align="center" width="100%">
                              <VStack gap={1}>
                                <HStack gap={1}>
                                  <Badge label={`#${t.id}`} variant="neutral" />
                                  <Badge label={t.assigned_agent_slug} variant="info" />
                                  <Text size="sm" weight="semibold">
                                    {t.title}
                                  </Text>
                                </HStack>
                                <Text type="supporting" color="secondary">
                                  {t.objective}
                                </Text>
                              </VStack>
                              <Badge
                                label={t.status}
                                variant={
                                  t.status === "completed"
                                    ? "success"
                                    : t.status === "failed"
                                    ? "error"
                                    : "neutral"
                                }
                              />
                            </HStack>
                            {t.error_message && (
                              <Banner
                                status={t.status === "failed" ? "error" : "warning"}
                                container="section"
                                title={t.status === "failed" ? "Task Error" : "Task Deferred"}
                                description={t.error_message}
                              />
                            )}
                          </VStack>
                        </Card>
                      ))
                    )}
                  </VStack>
                </Card>
              )}
            </VStack>
          </LayoutContent>
        }
      />

      <AgentSoulModal
        agent={selectedAgent}
        isOpen={soulModalOpen}
        onOpenChange={setSoulModalOpen}
        onSaved={() => void loadOffice()}
        onNotify={onNotify}
      />

      <Dialog
        isOpen={selectedLoggedReport !== null}
        onOpenChange={(open) => {
          if (!open) setSelectedLoggedReport(null);
        }}
      >
        <DialogHeader
          title={
            selectedLoggedReport
              ? `Logged Office Report #${selectedLoggedReport.id}`
              : "Logged Office Report"
          }
        />
        {selectedLoggedReport && (
          <VStack gap={3}>
            <HStack gap={2} wrap="wrap">
              <Badge label={selectedLoggedReport.author} variant="info" />
              <Text type="supporting" color="secondary">
                {formatTime(selectedLoggedReport.logged_at)}
              </Text>
              {selectedLoggedReport.snapshot_saved && (
                <Badge label="Snapshot Saved" variant="success" />
              )}
              {selectedLoggedReport.telegram_sent && (
                <Badge label="Telegram Sent" variant="info" />
              )}
            </HStack>
            {selectedLoggedReport.note && (
              <Banner
                status="info"
                container="section"
                title="Operator Note"
                description={selectedLoggedReport.note}
              />
            )}
            <CodeBlock
              title="Logged Brief Report"
              language={selectedLoggedReport.markdown ? "markdown" : "plaintext"}
              code={selectedLoggedReport.markdown || selectedLoggedReport.summary_text}
              hasCopyButton
              isWrapped
              width="100%"
              maxHeight={420}
              container="section"
            />
          </VStack>
        )}
      </Dialog>

      <Dialog isOpen={selectedCycle !== null} onOpenChange={(open) => { if (!open) setSelectedCycle(null); }}>
        <DialogHeader
          title={selectedCycle ? `Cycle #${selectedCycle.id} (${selectedCycle.agent_slug} · ${selectedCycle.entity_id})` : "Cycle Detail"}
        />
        {selectedCycle && (
          <VStack gap={3}>
            <HStack gap={2} wrap="wrap">
              <Badge label={selectedCycle.channel} variant="info" />
              <Badge label={`Iter ${selectedCycle.iteration}/${selectedCycle.max_iterations}`} variant="neutral" />
              <Badge
                label={selectedCycle.reevaluation_verdict}
                variant={VERDICT_BADGE_VARIANT[selectedCycle.reevaluation_verdict] ?? "neutral"}
              />
            </HStack>
            {selectedCycle.reevaluation_verdict === "rollback" && (
              <Banner
                status="error"
                title="Auto-Rolled Back"
                description="Restored pre-execution MariaDB SEO snapshot and activated 30-day re-edit cooldown."
              />
            )}
            <Card>
              <VStack gap={1}>
                <Text size="sm" weight="semibold">Aimed Result</Text>
                <Text type="code" size="sm">{safeFormatJson(selectedCycle.aimed_result_json)}</Text>
              </VStack>
            </Card>
            <Card>
              <VStack gap={1}>
                <Text size="sm" weight="semibold">Baseline Snapshot</Text>
                <Text type="code" size="sm">{safeFormatJson(selectedCycle.baseline_snapshot_json)}</Text>
              </VStack>
            </Card>
            <Card>
              <VStack gap={1}>
                <Text size="sm" weight="semibold">Gained Result</Text>
                <Text type="code" size="sm">{safeFormatJson(selectedCycle.gained_result_json)}</Text>
              </VStack>
            </Card>
            <Card>
              <VStack gap={1}>
                <Text size="sm" weight="semibold">Drawback Analysis</Text>
                <Text type="code" size="sm">{safeFormatJson(selectedCycle.drawback_json)}</Text>
              </VStack>
            </Card>
            {selectedCycle.channel === "onpage_seo" && selectedCycle.reevaluation_verdict !== "rollback" && (
              <Button
                label={rollingBackId === selectedCycle.id ? "Rolling back..." : "Force Rollback to Baseline"}
                variant="destructive"
                size="sm"
                isDisabled={rollingBackId === selectedCycle.id}
                onClick={() => void handleForceRollback(selectedCycle.id)}
              />
            )}
          </VStack>
        )}
      </Dialog>
    </>
  );
}
