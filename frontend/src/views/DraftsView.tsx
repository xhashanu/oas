import { useEffect, useMemo, useState } from "react";
import { Check, Plus, RefreshCw, Send, ShieldCheck, Sparkles, X } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { ClickableCard } from "@astryxdesign/core/ClickableCard";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import { api, Draft, WorkspaceAccount } from "../api/client";
import { DataTableViewOptions } from "../components/DataTableViewOptions";
import { formatTime, StatusBadge } from "../components/ui";
import { useViewOptions } from "../hooks/useViewOptions";

const DRAFT_TABS = ["pending", "approved", "queued_send", "sent", "rejected", "failed", "all"] as const;
const VARIANT_OPTIONS = [
  { value: "default", label: "default (Direct Broken-Link)" },
  { value: "value_first", label: "value_first (Value-First)" },
  { value: "concise_nudge", label: "concise_nudge (Concise Nudge)" },
  { value: "auto", label: "auto (Balanced A/B Rotation)" },
];
const DRAFT_PRESETS = [
  { id: "step_1", label: "Step 1 Only" },
  { id: "followups", label: "Follow-Ups (2 & 3)" },
  { id: "variant_auto", label: "A/B Variants Only" },
];

export function DraftsView({
  onNotify,
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  embedded?: boolean;
}) {
  const [statusFilter, setStatusFilter] = useState("pending");
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [workspaces, setWorkspaces] = useState<WorkspaceAccount[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [editSubject, setEditSubject] = useState("");
  const [editBody, setEditBody] = useState("");
  const [rejectReason, setRejectReason] = useState("");
  const [showRejectModal, setShowRejectModal] = useState(false);
  const [batchAccount, setBatchAccount] = useState("auto");
  const [runningFollowups, setRunningFollowups] = useState(false);
  const [lintingDraft, setLintingDraft] = useState(false);
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [newProspectId, setNewProspectId] = useState(1);
  const [newStep, setNewStep] = useState(1);
  const [newVariant, setNewVariant] = useState("default");
  const viewOpts = useViewOptions("oas.view.drafts", { density: "compact", layout: "table" });

  const load = async () => {
    try {
      const [dRes, wRes] = await Promise.all([api.listDrafts(statusFilter), api.listWorkspaces()]);
      setDrafts(dRes.drafts);
      const outreachAccts = wRes.workspaces.filter((w) => w.account_role !== "workspace_ops");
      setWorkspaces(outreachAccts);
      if (outreachAccts.length === 0) {
        setBatchAccount("");
      } else if (
        batchAccount !== "auto" &&
        (!batchAccount || !outreachAccts.some((w) => w.label === batchAccount))
      ) {
        setBatchAccount("auto");
      }
      if (dRes.drafts.length > 0) {
        const current = dRes.drafts.find((d) => d.id === selectedId) ?? dRes.drafts[0];
        setSelectedId(current.id);
        setEditSubject(current.subject);
        setEditBody(current.body_text);
      } else {
        setSelectedId(null);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load drafts", "error");
    }
  };

  useEffect(() => {
    void load();
  }, [statusFilter]);

  const displayedDrafts = useMemo(() => {
    const preset = viewOpts.options.activePreset;
    if (!preset) return drafts;
    if (preset === "step_1") return drafts.filter((d) => d.step_number === 1);
    if (preset === "followups") return drafts.filter((d) => d.step_number >= 2);
    if (preset === "variant_auto") {
      return drafts.filter((d) => (d.template_variant || "default") !== "default");
    }
    return drafts;
  }, [drafts, viewOpts.options.activePreset]);

  const selected = displayedDrafts.find((d) => d.id === selectedId) ?? drafts.find((d) => d.id === selectedId) ?? null;

  const selectDraft = (d: Draft) => {
    setSelectedId(d.id);
    setEditSubject(d.subject);
    setEditBody(d.body_text);
    setShowRejectModal(false);
  };

  const handleSave = async () => {
    if (!selected) return;
    try {
      await api.editDraft(selected.id, { subject: editSubject, body_text: editBody });
      onNotify(`Saved edits on Draft #${selected.id}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Save failed", "error");
    }
  };

  const handleApprove = async () => {
    if (!selected) return;
    try {
      await api.approveDraft(selected.id);
      onNotify(`Draft #${selected.id} approved`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Approve failed", "error");
    }
  };

  const handleReject = async () => {
    if (!selected || !rejectReason.trim()) return;
    try {
      await api.rejectDraft(selected.id, rejectReason.trim());
      setRejectReason("");
      setShowRejectModal(false);
      onNotify(`Draft #${selected.id} rejected`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Reject failed", "error");
    }
  };

  const handleSendNow = async () => {
    if (!selected) return;
    const chosen = batchAccount === "auto" ? undefined : workspaces.find((w) => w.label === batchAccount);
    try {
      await api.sendDraftNow(selected.id, chosen?.id);
      onNotify(`Draft #${selected.id} dispatched via Gmail API`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Send failed", "error");
    }
  };

  const handleEnqueueBatch = async () => {
    if (!batchAccount) return;
    try {
      const res = await api.sendBatch(batchAccount, 5);
      const assignEntries = Object.entries(res.account_assignments ?? {});
      const assignSummary =
        assignEntries.length > 0
          ? ` (${assignEntries.map(([lbl, cnt]) => `${lbl}: ${cnt}`).join(", ")})`
          : "";
      onNotify(`Queued ${res.enqueued} staggered send job(s)${assignSummary}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Batch enqueue failed", "error");
    }
  };

  const handleLintDraft = async () => {
    if (!selected) return;
    setLintingDraft(true);
    try {
      const res = await api.lintDraft(selected.id);
      const warns = res.quality_warnings ?? [];
      const blocking = res.lint?.blocking_errors ?? warns.filter((w) => w.severity === "error").length;
      if (warns.length === 0) {
        onNotify(`Draft #${selected.id} passed pre-flight quality checks`);
      } else {
        onNotify(
          `Draft #${selected.id}: ${warns.length} warning(s) (${blocking} blocking)`,
          blocking > 0 ? "error" : "info"
        );
      }
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Quality check failed", "error");
    } finally {
      setLintingDraft(false);
    }
  };

  const handleRunFollowupBatch = async () => {
    setRunningFollowups(true);
    try {
      const res = await api.runFollowupBatch({ limit: 25, template_variant: "auto" });
      onNotify(
        `Follow-up batch: ${res.drafts_created} draft(s) created (${res.candidates_checked} checked)`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Follow-up batch failed", "error");
    } finally {
      setRunningFollowups(false);
    }
  };

  const handleCreateCustomDraft = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.createDraft({
        prospect_id: newProspectId,
        step_number: newStep,
        template_variant: newVariant,
      });
      setShowCreateModal(false);
      onNotify(`Created Step ${newStep} draft (${newVariant}) for Prospect #${newProspectId}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Draft creation failed", "error");
    }
  };

  const isEditable = Boolean(selected && ["pending", "approved", "failed"].includes(selected.status));
  const workspaceOptions = [
    { value: "auto", label: "Auto-Rotate (MX + Capacity)" },
    ...workspaces.map((w) => ({
      value: w.label,
      label: `${w.label} (${w.sent_last_24h}/${w.daily_cap})`,
    })),
  ];

  const draftActions = (
    <HStack gap={2} align="center" wrap="wrap">
      <Button
        variant="secondary"
        size="sm"
        icon={<Plus className="w-3.5 h-3.5" />}
        label="New Draft"
        onClick={() => setShowCreateModal(true)}
      />
      <Button
        variant="secondary"
        size="sm"
        isLoading={runningFollowups}
        isDisabled={runningFollowups}
        icon={<Sparkles className="w-3.5 h-3.5" />}
        label={runningFollowups ? "Drafting..." : "Run Follow-Up Batch"}
        onClick={() => void handleRunFollowupBatch()}
      />
      {workspaces.length > 0 && (
        <>
          <Selector
            label="Sending account"
            isLabelHidden
            size="sm"
            width={220}
            options={workspaceOptions}
            value={batchAccount || "auto"}
            onChange={(val) => setBatchAccount(val)}
          />
          <Button
            variant="primary"
            size="sm"
            label="Enqueue Staggered Batch"
            onClick={() => void handleEnqueueBatch()}
          />
        </>
      )}
      <DataTableViewOptions
        density={viewOpts.options.density}
        onDensityChange={viewOpts.setDensity}
        layout={viewOpts.options.layout}
        onLayoutChange={viewOpts.setLayout}
        layoutLabels={{ table: "Split", cards: "Cards" }}
        presets={DRAFT_PRESETS}
        activePreset={viewOpts.options.activePreset}
        onSelectPreset={viewOpts.setActivePreset}
        onReset={viewOpts.resetOptions}
      />
      <Button
        variant="ghost"
        size="sm"
        isIconOnly
        label="Refresh drafts"
        icon={<RefreshCw className="w-3.5 h-3.5" />}
        onClick={() => void load()}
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
                <Heading level={1}>Drafts Approval Queue</Heading>
                <Text type="supporting" color="secondary">
                  Owner review gate before Gmail dispatch with automatic RFC 8058 footer preservation
                </Text>
              </VStack>
              {draftActions}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={4}>
            {embedded && <HStack justify="end">{draftActions}</HStack>}
            <TabList value={statusFilter} onChange={setStatusFilter} size="sm" hasDivider>
              {DRAFT_TABS.map((st) => (
                <Tab key={st} value={st} label={st} />
              ))}
            </TabList>

            {viewOpts.options.layout === "cards" ? (
              displayedDrafts.length === 0 ? (
                <Card padding={5} elevation="low">
                  <EmptyState
                    title={`No drafts in '${statusFilter}' state`}
                    description="Generate drafts from verified prospects or adjust the filter tab."
                    isCompact
                  />
                </Card>
              ) : (
                <Grid columns={{ minWidth: 280, max: 3 }} gap={3}>
                  {displayedDrafts.map((d) => {
                    const active = d.id === selectedId;
                    return (
                      <ClickableCard
                        key={d.id}
                        label={`Select draft ${d.id}: ${d.subject}`}
                        padding={viewOpts.options.density === "relaxed" ? 5 : 3}
                        variant={active ? "muted" : "default"}
                        elevation={active ? "med" : "low"}
                        onClick={() => {
                          selectDraft(d);
                          viewOpts.setLayout("table");
                        }}
                      >
                        <VStack gap={1.5}>
                          <HStack justify="between" align="center" gap={2}>
                            <Text type="supporting" color="secondary" hasTabularNumbers>
                              #{d.id} · Step {d.step_number}
                            </Text>
                            <StatusBadge value={d.status} />
                          </HStack>
                          <Text type="label" maxLines={1}>
                            {d.subject}
                          </Text>
                          <HStack justify="between" align="center" gap={2}>
                            <Text type="supporting" color="secondary" maxLines={1}>
                              {d.contact_email ?? d.prospect_domain}
                            </Text>
                            <Badge variant="neutral" label={d.template_variant || "default"} />
                          </HStack>
                        </VStack>
                      </ClickableCard>
                    );
                  })}
                </Grid>
              )
            ) : (
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
              <div className="lg:col-span-4">
                <VStack gap={2}>
                  {displayedDrafts.length === 0 ? (
                    <Card padding={5} elevation="low">
                      <EmptyState
                        title={`No drafts in '${statusFilter}' state`}
                        description="Generate drafts from verified prospects or adjust the filter tab."
                        isCompact
                      />
                    </Card>
                  ) : (
                    displayedDrafts.map((d) => {
                      const active = d.id === selectedId;
                      return (
                        <ClickableCard
                          key={d.id}
                          label={`Select draft ${d.id}: ${d.subject}`}
                          padding={viewOpts.options.density === "relaxed" ? 4 : 3}
                          variant={active ? "muted" : "default"}
                          elevation={active ? "med" : "low"}
                          onClick={() => selectDraft(d)}
                        >
                          <VStack gap={1}>
                            <HStack justify="between" align="center" gap={2}>
                              <Text type="supporting" color="secondary" hasTabularNumbers>
                                #{d.id} · v{d.version} · Step {d.step_number}
                              </Text>
                              <HStack gap={1} align="center">
                                <Badge variant="neutral" label={d.template_variant || "default"} />
                                {d.approved_by?.startsWith("auto:") && (
                                  <Badge
                                    variant="info"
                                    label={
                                      d.approved_by.includes("tier3")
                                        ? "Auto-Approved (Tier 3)"
                                        : "Auto-Approved (Tier 2)"
                                    }
                                  />
                                )}
                                {d.quality_warnings && d.quality_warnings.length > 0 && (
                                  <Badge
                                    variant={
                                      d.quality_warnings.some((w) => w.severity === "error")
                                        ? "error"
                                        : "warning"
                                    }
                                    label={`${d.quality_warnings.length} lint`}
                                  />
                                )}
                                <StatusBadge value={d.status} />
                              </HStack>
                            </HStack>
                            <Text type="label" maxLines={1}>
                              {d.subject}
                            </Text>
                            <Text type="supporting" color="secondary" maxLines={1}>
                              {d.contact_email ?? d.prospect_domain}
                            </Text>
                          </VStack>
                        </ClickableCard>
                      );
                    })
                  )}
                </VStack>
              </div>

              <div className="lg:col-span-8">
                {selected ? (
                  <Card padding={5} elevation="low">
                    <VStack gap={4}>
                      <HStack justify="between" align="center" gap={3} wrap="wrap">
                        <VStack gap={0.5}>
                          <Heading level={3}>
                            Draft #{selected.id} (v{selected.version})
                          </Heading>
                          <Text type="supporting" color="secondary">
                            Created {formatTime(selected.created_at)} by {selected.created_by}
                          </Text>
                        </VStack>
                        <HStack gap={2} align="center">
                          <Badge variant="info" label={selected.template_variant || "default"} />
                          {selected.approved_by?.startsWith("auto:") && (
                            <Badge
                              variant="info"
                              label={
                                selected.approved_by.includes("tier3")
                                  ? "Auto-Approved (Tier 3)"
                                  : "Auto-Approved (Tier 2)"
                              }
                            />
                          )}
                          <StatusBadge value={selected.status} />
                        </HStack>
                      </HStack>

                      <Section variant="muted" padding={3}>
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                          <VStack gap={0}>
                            <Text type="supporting" color="secondary">
                              Recipient
                            </Text>
                            <Text type="label">{selected.contact_email || "—"}</Text>
                          </VStack>
                          <VStack gap={0}>
                            <Text type="supporting" color="secondary">
                              Sender Domain
                            </Text>
                            <Text type="label">{selected.sender_domain}</Text>
                          </VStack>
                          <VStack gap={0} className="sm:col-span-2">
                            <Text type="supporting" color="secondary">
                              Target Page
                            </Text>
                            <Text type="code" maxLines={1}>
                              {selected.target_url}
                            </Text>
                          </VStack>
                          {selected.broken_url && (
                            <VStack gap={0} className="sm:col-span-2">
                              <Text type="supporting" color="secondary">
                                Broken Link
                              </Text>
                              <Text type="code" maxLines={1}>
                                {selected.broken_url}
                              </Text>
                            </VStack>
                          )}
                        </div>
                      </Section>

                      <TextInput
                        label="Subject"
                        value={editSubject}
                        onChange={(val) => setEditSubject(val)}
                        isDisabled={!isEditable}
                      />

                      <TextArea
                        label="Body (RFC 8058 footer token preserved automatically)"
                        rows={10}
                        value={editBody}
                        onChange={(val) => setEditBody(val)}
                        isDisabled={!isEditable}
                      />

                      {selected.quality_warnings && selected.quality_warnings.length > 0 && (
                        <Banner
                          status={
                            selected.quality_warnings.some((w) => w.severity === "error")
                              ? "error"
                              : "warning"
                          }
                          container="card"
                          title={`Pre-Flight Quality Checks (${selected.quality_warnings.length})`}
                          description={selected.quality_warnings
                            .map((w) => `[${w.severity.toUpperCase()}] ${w.code}: ${w.message}`)
                            .join(" · ")}
                        />
                      )}

                      {selected.rejection_reason && (
                        <Banner
                          status="error"
                          container="card"
                          title="Draft Rejected"
                          description={selected.rejection_reason}
                        />
                      )}

                      <Divider />

                      <HStack gap={2} align="center" wrap="wrap">
                        <Button
                          variant="secondary"
                          icon={<ShieldCheck className="w-3.5 h-3.5" />}
                          isLoading={lintingDraft}
                          isDisabled={lintingDraft}
                          label={lintingDraft ? "Checking..." : "Re-check Quality"}
                          onClick={() => void handleLintDraft()}
                        />
                        {isEditable && (
                          <Button
                            variant="secondary"
                            label="Save Edits"
                            onClick={() => void handleSave()}
                          />
                        )}
                        {selected.status === "pending" && (
                          <>
                            <Button
                              variant="primary"
                              icon={<Check className="w-3.5 h-3.5" />}
                              label="Approve"
                              onClick={() => void handleApprove()}
                            />
                            <Button
                              variant="destructive"
                              icon={<X className="w-3.5 h-3.5" />}
                              label="Reject"
                              onClick={() => setShowRejectModal(true)}
                            />
                          </>
                        )}
                        {selected.status === "approved" && (
                          <Button
                            variant="primary"
                            icon={<Send className="w-3.5 h-3.5" />}
                            label="Send Now (Direct)"
                            onClick={() => void handleSendNow()}
                          />
                        )}
                      </HStack>
                    </VStack>
                  </Card>
                ) : (
                  <Card padding={6} elevation="low">
                    <EmptyState
                      title="No Draft Selected"
                      description="Select a draft on the left to inspect, edit, approve, or send."
                      isCompact
                    />
                  </Card>
                )}
              </div>
            </div>
            )}
          </VStack>

          <Dialog
            isOpen={showCreateModal}
            onOpenChange={setShowCreateModal}
            width={460}
            purpose="form"
            padding={0}
          >
            <form onSubmit={(e) => void handleCreateCustomDraft(e)}>
              <Layout
                height="auto"
                header={
                  <DialogHeader
                    title="Generate Outreach Draft"
                    subtitle="Choose prospect ID, step, and A/B template variant"
                    onOpenChange={setShowCreateModal}
                    hasDivider
                  />
                }
                content={
                  <LayoutContent padding={4}>
                    <FormLayout>
                      <NumberInput
                        label="Prospect ID"
                        min={1}
                        isIntegerOnly
                        value={newProspectId}
                        onChange={(val) => setNewProspectId(val)}
                      />
                      <NumberInput
                        label="Step Number (1-3)"
                        min={1}
                        max={3}
                        isIntegerOnly
                        hasNumberSteppers
                        value={newStep}
                        onChange={(val) => setNewStep(val)}
                      />
                      <Selector
                        label="Template Variant"
                        options={VARIANT_OPTIONS}
                        value={newVariant}
                        onChange={(val) => setNewVariant(val)}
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
                        onClick={() => setShowCreateModal(false)}
                      />
                      <Button type="submit" variant="primary" label="Create Draft" />
                    </HStack>
                  </LayoutFooter>
                }
              />
            </form>
          </Dialog>

          <Dialog
            isOpen={showRejectModal}
            onOpenChange={setShowRejectModal}
            width={460}
            purpose="form"
            padding={0}
          >
            <Layout
              height="auto"
              header={
                <DialogHeader
                  title={selected ? `Reject Draft #${selected.id}` : "Reject Draft"}
                  subtitle="Provide a reason recorded in the draft audit history"
                  onOpenChange={setShowRejectModal}
                  hasDivider
                />
              }
              content={
                <LayoutContent padding={4}>
                  <TextArea
                    label="Rejection Reason"
                    isRequired
                    rows={3}
                    placeholder="Off-tone hook, incorrect broken URL, or do-not-contact domain..."
                    value={rejectReason}
                    onChange={(val) => setRejectReason(val)}
                  />
                </LayoutContent>
              }
              footer={
                <LayoutFooter hasDivider>
                  <HStack justify="end" gap={2}>
                    <Button
                      variant="secondary"
                      label="Cancel"
                      onClick={() => setShowRejectModal(false)}
                    />
                    <Button
                      variant="destructive"
                      label="Confirm Reject"
                      isDisabled={!rejectReason.trim()}
                      onClick={() => void handleReject()}
                    />
                  </HStack>
                </LayoutFooter>
              }
            />
          </Dialog>
        </LayoutContent>
      }
    />
  );
}
