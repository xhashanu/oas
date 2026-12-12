import { useCallback, useEffect, useState } from "react";
import { Bot, Brain, Play, RefreshCw, Trash2, Users } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  AgentMeetingDetail,
  AgentMemoryItem,
  AgentProfileItem,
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

type OfficeSubtab = "meetings" | "context" | "memory" | "tasks";

export function OfficeRoomView({
  onNotify,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [state, setState] = useState<OfficeRoomStateResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedAgent, setSelectedAgent] = useState<AgentProfileItem | null>(null);
  const [soulModalOpen, setSoulModalOpen] = useState(false);
  const [subtab, setSubtab] = useState<OfficeSubtab>("meetings");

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

  if (loading && !state) {
    return <LoadingState text="Loading OAS Office Room..." />;
  }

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
    </>
  );
}
