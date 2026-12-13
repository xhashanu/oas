import { useCallback, useEffect, useState } from "react";
import { Bot, Brain, Play, RefreshCw, RotateCcw, Send, Trash2, TrendingUp, Users } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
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
  OfficeRoomStateResponse,
} from "../api/client";
import { AgentSoulModal } from "../components/AgentSoulModal";
import { LoadingState } from "../components/ui";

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
                        {(activeMeeting.messages ?? []).map((m) => (
                          <Card key={m.id}>
                            <VStack gap={1}>
                              <Badge label={m.speaker_slug.toUpperCase()} variant="neutral" />
                              <Text size="sm">{m.message_md}</Text>
                            </VStack>
                          </Card>
                        ))}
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
                          <HStack justify="between" align="center" width="100%">
                            <VStack gap={1}>
                              <HStack gap={1}>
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
