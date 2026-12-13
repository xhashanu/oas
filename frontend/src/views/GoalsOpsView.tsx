import React, { useCallback, useEffect, useState } from "react";
import {
  Calendar,
  CheckCircle2,
  FileSpreadsheet,
  Plus,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { AlertDialog } from "@astryxdesign/core/AlertDialog";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  GoalCadence,
  GoalType,
  GrowthGoal,
  SyncStateItem,
  WorkspaceSyncStatusResponse,
} from "../api/client";
import { SyncFreshnessBar } from "../components/SyncFreshnessBar";
import { formatTime, StatusBadge } from "../components/ui";

const METRIC_KEYS = [
  "gsc.clicks_daily",
  "gsc.clicks_7d",
  "gsc.impressions_7d",
  "gsc.indexed_pages",
  "ga4.sessions_daily",
  "ga4.engaged_sessions_7d",
  "ga4.active_users_28d",
  "outreach.sent_24h",
  "outreach.replies_7d",
  "outreach.wins_30d",
  "engineering.bugs_resolved_7d",
  "engineering.prs_merged_7d",
].map((mk) => ({ value: mk, label: mk }));

const CADENCE_OPTIONS = [
  { value: "daily", label: "daily" },
  { value: "weekly", label: "weekly" },
  { value: "milestone", label: "milestone" },
];

const GOAL_TYPE_OPTIONS = [
  { value: "automated_metric", label: "automated_metric" },
  { value: "codebase_pr", label: "codebase_pr" },
  { value: "bug_fix", label: "bug_fix" },
  { value: "outreach", label: "outreach" },
  { value: "manual", label: "manual" },
];

function GoalCardRow({
  goal,
  onIncrement,
  onToggleStatus,
  onRequestDelete,
}: {
  goal: GrowthGoal;
  onIncrement: (g: GrowthGoal, delta: number) => void;
  onToggleStatus: (g: GrowthGoal) => void;
  onRequestDelete: (id: number) => void;
}) {
  const isAuto = goal.goal_type === "automated_metric";
  const progressVariant =
    goal.status === "achieved" ? "success" : goal.status === "missed" ? "error" : "accent";

  return (
    <Card padding={4} elevation="none">
      <VStack gap={3}>
        <HStack justify="between" align="start" gap={2} wrap="wrap">
          <VStack gap={1} style={{ flex: "1 1 220px" }}>
            <HStack gap={1.5} align="center" wrap="wrap">
              <Text type="label">{goal.title}</Text>
              <StatusBadge value={goal.status} />
              <Badge
                variant={isAuto ? "info" : "neutral"}
                label={isAuto ? `Auto: ${goal.metric_key}` : goal.goal_type}
              />
              {goal.is_recurring && <Badge variant="cyan" label="Recurring" />}
            </HStack>
            {goal.description && (
              <Text type="supporting" color="secondary">
                {goal.description}
              </Text>
            )}
            <Text type="code" color="secondary" hasTabularNumbers>
              {goal.period_start} &rarr; {goal.period_end}
              {goal.linked_entity_type && goal.linked_entity_id
                ? ` · ${goal.linked_entity_type}#${goal.linked_entity_id}`
                : ""}
            </Text>
          </VStack>

          <HStack gap={1.5} align="center">
            {!isAuto && goal.status === "active" && (
              <Button
                variant="secondary"
                size="sm"
                label="+1"
                onClick={() => onIncrement(goal, 1)}
              />
            )}
            <Button
              variant="secondary"
              size="sm"
              label={
                goal.status === "paused"
                  ? "Resume"
                  : goal.status === "active"
                    ? "Complete"
                    : "Reopen"
              }
              onClick={() => onToggleStatus(goal)}
            />
            <Button
              variant="destructive"
              size="sm"
              isIconOnly
              icon={<Trash2 className="w-3.5 h-3.5" />}
              label="Delete goal"
              onClick={() => onRequestDelete(goal.id)}
            />
          </HStack>
        </HStack>

        <ProgressBar
          label="Progress"
          value={goal.current_value}
          max={Math.max(0.1, goal.target_value)}
          hasValueLabel
          formatValueLabel={(v, m) =>
            `${v} / ${m} ${goal.unit} (${m > 0 ? Math.min(100, Math.round((v / m) * 100)) : 0}%)`
          }
          variant={progressVariant}
        />
      </VStack>
    </Card>
  );
}

export function GoalsOpsView({
  onNotify,
  onNavigate,
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate?: (tab: string) => void;
  embedded?: boolean;
}) {
  const [goals, setGoals] = useState<GrowthGoal[]>([]);
  const [syncStatus, setSyncStatus] = useState<WorkspaceSyncStatusResponse | null>(null);
  const [syncStates, setSyncStates] = useState<SyncStateItem[]>([]);
  const [showCreate, setShowCreate] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [deleteGoalId, setDeleteGoalId] = useState<number | null>(null);
  const [reconcileInfo, setReconcileInfo] = useState<{
    reconciled: number;
    conflicts: Array<Record<string, unknown>>;
    skippedFinalized: number;
  } | null>(null);

  const [form, setForm] = useState<{
    title: string;
    description: string;
    cadence: GoalCadence;
    goal_type: GoalType;
    metric_key: string;
    target_value: number;
    unit: string;
    is_recurring: boolean;
  }>({
    title: "",
    description: "",
    cadence: "weekly",
    goal_type: "automated_metric",
    metric_key: "gsc.clicks_7d",
    target_value: 100,
    unit: "clicks",
    is_recurring: true,
  });

  const load = useCallback(async () => {
    try {
      const [gRes, sRes, sysSyncRes] = await Promise.all([
        api.listGoals({ limit: 200 }),
        api.getWorkspaceSyncStatus(),
        api.getSyncStatus(),
      ]);
      setGoals(gRes.goals);
      setSyncStatus(sRes);
      setSyncStates(sysSyncRes.states);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load goals & sync status", "error");
    }
  }, [onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleCreateGoal = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.createGoal({
        title: form.title,
        description: form.description || null,
        cadence: form.cadence,
        goal_type: form.goal_type,
        metric_key: form.goal_type === "automated_metric" ? form.metric_key : null,
        target_value: form.target_value,
        unit: form.unit,
        is_recurring: form.is_recurring,
      });
      setShowCreate(false);
      setForm((p) => ({ ...p, title: "", description: "" }));
      onNotify("Goal created");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Goal creation failed", "error");
    }
  };

  const handleEvaluate = async () => {
    setBusyAction("evaluate");
    try {
      const res = await api.evaluateGoals(false);
      onNotify(
        `Evaluated ${String(res.evaluated ?? 0)} goals (${String(res.achieved ?? 0)} achieved)`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Goal evaluation failed", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const handleSync = async (calendar: boolean, sheets: boolean, force = false) => {
    setBusyAction(force ? "force_all" : calendar ? "calendar" : "sheets");
    try {
      const res = await api.runWorkspaceSync({ calendar, sheets, force });
      const calInfo = res.calendar as Record<string, unknown> | undefined;
      const sheetInfo = res.sheets as Record<string, unknown> | undefined;
      if (
        res.status === "skipped_fresh" ||
        calInfo?.status === "skipped_fresh" ||
        sheetInfo?.status === "skipped_fresh"
      ) {
        onNotify(
          `Workspace Ops unchanged (${String(
            calInfo?.calls_saved_count ?? sheetInfo?.calls_saved_count ?? 0
          )} API calls saved). Click Force Sync All to overwrite.`
        );
      } else if (calendar && calInfo?.skipped && !sheets) {
        onNotify(String(calInfo.reason ?? "Calendar sync skipped"), "error");
      } else if (sheets && sheetInfo?.skipped && !calendar) {
        onNotify(String(sheetInfo.reason ?? "Sheet sync skipped"), "error");
      } else {
        onNotify(
          force
            ? "Force-synced Goals Calendar & 4-tab Master Google Sheet"
            : calendar
              ? "Synced goals to Google Calendar"
              : "Synced 4 tabs to Master Google Sheet"
        );
      }
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Workspace sync failed", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const handleReconcileGoals = async () => {
    setBusyAction("reconcile");
    try {
      const res = await api.reconcileGoalsFromSheet({});
      if (res.skipped) {
        onNotify(String(res.reason ?? "Goal reconciliation skipped"), "error");
        return;
      }
      setReconcileInfo({
        reconciled: res.reconciled.length,
        conflicts: res.conflicts,
        skippedFinalized: res.skipped_finalized,
      });
      onNotify(
        `Reconciled ${res.reconciled.length} goal(s) from ${res.tab ?? "Goals_Board"}${
          res.conflicts.length > 0 ? ` (${res.conflicts.length} conflict(s), DB kept)` : ""
        }`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Goals_Board reconciliation failed", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const handleIncrement = async (g: GrowthGoal, delta: number) => {
    try {
      await api.updateGoal(g.id, { current_value: g.current_value + delta });
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to update goal", "error");
    }
  };

  const handleToggleStatus = async (g: GrowthGoal) => {
    const next = g.status === "active" ? "achieved" : "active";
    try {
      await api.updateGoal(g.id, {
        status: next,
        current_value:
          next === "achieved" ? Math.max(g.current_value, g.target_value) : g.current_value,
      });
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to update goal status", "error");
    }
  };

  const confirmDelete = async () => {
    if (deleteGoalId === null) return;
    setBusyAction("delete_goal");
    try {
      await api.deleteGoal(deleteGoalId);
      onNotify(`Deleted goal #${deleteGoalId}`);
      setDeleteGoalId(null);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Delete failed", "error");
    } finally {
      setBusyAction(null);
    }
  };

  const calBinding =
    syncStatus?.bindings.find((b) => b.binding_type === "calendar_goals" && b.is_primary) ??
    syncStatus?.bindings.find((b) => b.binding_type === "calendar_goals");
  const sheetBinding =
    syncStatus?.bindings.find((b) => b.binding_type === "sheet_master" && b.is_primary) ??
    syncStatus?.bindings.find((b) => b.binding_type === "sheet_master");
  const calSyncState = syncStates.find((s) => s.resource_key === "workspace_ops:calendar") ?? null;
  const sheetSyncState = syncStates.find((s) => s.resource_key === "workspace_ops:sheet") ?? null;
  const calId = calBinding?.external_id ?? syncStatus?.env_defaults.google_calendar_id;
  const sheetId = sheetBinding?.external_id ?? syncStatus?.env_defaults.google_sheet_id;

  const dailyGoals = goals.filter((g) => g.cadence === "daily");
  const weeklyGoals = goals.filter((g) => g.cadence === "weekly" || g.cadence === "milestone");

  const goalHeaderActions = (
    <HStack gap={2} align="center" wrap="wrap">
      <Button
        variant="secondary"
        size="sm"
        icon={<CheckCircle2 className="w-3.5 h-3.5" />}
        isLoading={busyAction === "evaluate"}
        isDisabled={busyAction !== null}
        label={busyAction === "evaluate" ? "Evaluating..." : "Evaluate Goals Now"}
        onClick={() => void handleEvaluate()}
      />
      <Button
        variant="primary"
        size="sm"
        icon={<Plus className="w-3.5 h-3.5" />}
        label="New Goal"
        onClick={() => setShowCreate(true)}
      />
      <Button
        variant="ghost"
        size="sm"
        isIconOnly
        label="Refresh goals"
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
                <Heading level={1}>Goals &amp; Workspace Ops Mirror</Heading>
                <Text type="supporting" color="secondary">
                  IST daily/weekly goals paired with dirty-hash Google Calendar blocks and 4-tab Master Google Sheet
                </Text>
              </VStack>
              {goalHeaderActions}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={5}>
            {embedded && <HStack justify="end">{goalHeaderActions}</HStack>}
            {/* Google Workspace Ops Mirror Status Strip */}
            <Card padding={5} elevation="low">
              <VStack gap={4}>
                <HStack justify="between" align="center" gap={3} wrap="wrap">
                  <VStack gap={0.5}>
                    <Heading level={3}>Google Workspace Ops Mirror</Heading>
                    <Text type="supporting" color="secondary">
                      Idempotent Calendar goal blocks + 4-tab Master Sheet (Daily_KPIs, Goals_Board, Bug_Reports, Codebase_PRs)
                    </Text>
                  </VStack>
                  <HStack gap={2} align="center" wrap="wrap">
                    {onNavigate && (
                      <Button
                        variant="ghost"
                        size="sm"
                        label="Configure Bindings in Settings →"
                        onClick={() => onNavigate("settings?tile=sync")}
                      />
                    )}
                    <Button
                      variant="secondary"
                      size="sm"
                      isLoading={busyAction === "calendar"}
                      isDisabled={busyAction !== null}
                      icon={<Calendar className="w-3.5 h-3.5" />}
                      label={busyAction === "calendar" ? "Syncing..." : "Sync Calendar"}
                      onClick={() => void handleSync(true, false)}
                    />
                    <Button
                      variant="secondary"
                      size="sm"
                      isLoading={busyAction === "reconcile"}
                      isDisabled={busyAction !== null}
                      label={busyAction === "reconcile" ? "Reconciling..." : "Reconcile from Sheet"}
                      onClick={() => void handleReconcileGoals()}
                    />
                    <Button
                      variant="secondary"
                      size="sm"
                      isLoading={busyAction === "sheets"}
                      isDisabled={busyAction !== null}
                      icon={<FileSpreadsheet className="w-3.5 h-3.5" />}
                      label={busyAction === "sheets" ? "Syncing..." : "Sync Sheet"}
                      onClick={() => void handleSync(false, true)}
                    />
                    <Button
                      variant="primary"
                      size="sm"
                      isLoading={busyAction === "force_all"}
                      isDisabled={busyAction !== null}
                      icon={<RefreshCw className="w-3.5 h-3.5" />}
                      label={busyAction === "force_all" ? "Forcing..." : "Force Sync All"}
                      onClick={() => void handleSync(true, true, true)}
                    />
                  </HStack>
                </HStack>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {/* Calendar Card (Read-only status) */}
                  <Section variant="muted" padding={4}>
                    <VStack gap={2}>
                      <SyncFreshnessBar state={calSyncState} dirtyHashMode />
                      <HStack justify="between" align="start" gap={2} wrap="wrap">
                        <VStack gap={0.5} style={{ flex: 1, minWidth: 180 }}>
                          <Heading level={4}>Google Calendar (Goals)</Heading>
                          <Text type="code" color="secondary" maxLines={1}>
                            {calId ?? "Unconfigured — bind in Settings → Analytics, Calendar & Sheets"}
                          </Text>
                          <Text type="supporting" color="secondary">
                            Last sync: {formatTime(calBinding?.last_synced_at)}
                            {calBinding?.last_error ? ` · Error: ${calBinding.last_error}` : ""}
                          </Text>
                        </VStack>
                        {calId && (
                          <Link
                            href={`https://calendar.google.com/calendar/r?cid=${encodeURIComponent(
                              calId
                            )}`}
                            isExternalLink
                          >
                            Open
                          </Link>
                        )}
                      </HStack>
                    </VStack>
                  </Section>

                  {/* Master Sheet Card (Read-only status) */}
                  <Section variant="muted" padding={4}>
                    <VStack gap={2}>
                      <SyncFreshnessBar state={sheetSyncState} dirtyHashMode />
                      <HStack justify="between" align="start" gap={2} wrap="wrap">
                        <VStack gap={0.5} style={{ flex: 1, minWidth: 180 }}>
                          <Heading level={4}>Master Google Sheet (4 Tabs)</Heading>
                          <Text type="code" color="secondary" maxLines={1}>
                            {sheetId ?? "Unconfigured — bind in Settings → Analytics, Calendar & Sheets"}
                          </Text>
                          <Text type="supporting" color="secondary">
                            Last sync: {formatTime(sheetBinding?.last_synced_at)}
                            {sheetBinding?.last_error ? ` · Error: ${sheetBinding.last_error}` : ""}
                          </Text>
                        </VStack>
                        {sheetId && (
                          <Link
                            href={`https://docs.google.com/spreadsheets/d/${encodeURIComponent(
                              sheetId
                            )}`}
                            isExternalLink
                          >
                            Open
                          </Link>
                        )}
                      </HStack>
                    </VStack>
                  </Section>
                </div>

                {reconcileInfo && reconcileInfo.conflicts.length > 0 && (
                  <Banner
                    status="warning"
                    container="card"
                    title={`Goals_Board Conflict Audit (${reconcileInfo.conflicts.length} — DB Retained)`}
                    description={reconcileInfo.conflicts
                      .map((c) => `Goal #${String(c.goal_id ?? "?")}: ${String(c.reason ?? "concurrent DB edit")}`)
                      .join(" · ")}
                  />
                )}
              </VStack>
            </Card>

            {/* Goals Columns */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
              <Card padding={5} elevation="low">
                <VStack gap={4}>
                  <VStack gap={0.5}>
                    <Heading level={3}>Daily Goals ({dailyGoals.length})</Heading>
                    <Text type="supporting" color="secondary">
                      Short-cycle daily execution &amp; traffic KPIs
                    </Text>
                  </VStack>
                  <Divider />
                  <VStack gap={3}>
                    {dailyGoals.map((g) => (
                      <GoalCardRow
                        key={g.id}
                        goal={g}
                        onIncrement={(goal, d) => void handleIncrement(goal, d)}
                        onToggleStatus={(goal) => void handleToggleStatus(goal)}
                        onRequestDelete={(id) => setDeleteGoalId(id)}
                      />
                    ))}
                    {dailyGoals.length === 0 && (
                      <EmptyState title="No daily goals defined yet" isCompact />
                    )}
                  </VStack>
                </VStack>
              </Card>

              <Card padding={5} elevation="low">
                <VStack gap={4}>
                  <VStack gap={0.5}>
                    <Heading level={3}>Weekly &amp; Milestone Goals ({weeklyGoals.length})</Heading>
                    <Text type="supporting" color="secondary">
                      Monday–Sunday sprints, PR batches, and growth targets
                    </Text>
                  </VStack>
                  <Divider />
                  <VStack gap={3}>
                    {weeklyGoals.map((g) => (
                      <GoalCardRow
                        key={g.id}
                        goal={g}
                        onIncrement={(goal, d) => void handleIncrement(goal, d)}
                        onToggleStatus={(goal) => void handleToggleStatus(goal)}
                        onRequestDelete={(id) => setDeleteGoalId(id)}
                      />
                    ))}
                    {weeklyGoals.length === 0 && (
                      <EmptyState title="No weekly or milestone goals defined yet" isCompact />
                    )}
                  </VStack>
                </VStack>
              </Card>
            </div>
          </VStack>

          {/* Create Goal Dialog */}
          <Dialog
            isOpen={showCreate}
            onOpenChange={setShowCreate}
            width={560}
            purpose="form"
            padding={0}
          >
            <form onSubmit={(e) => void handleCreateGoal(e)}>
              <Layout
                height="auto"
                header={
                  <DialogHeader
                    title="Create Daily / Weekly Growth Goal"
                    subtitle="IST rollover window with optional automated metric tracking"
                    onOpenChange={setShowCreate}
                    hasDivider
                  />
                }
                content={
                  <LayoutContent padding={4}>
                    <FormLayout>
                      <TextInput
                        label="Goal Title"
                        isRequired
                        placeholder="Hit 500 Weekly GSC Clicks"
                        value={form.title}
                        onChange={(val) => setForm({ ...form, title: val })}
                      />
                      <HStack gap={3}>
                        <div style={{ flex: 1 }}>
                          <Selector
                            label="Cadence"
                            options={CADENCE_OPTIONS}
                            value={form.cadence}
                            onChange={(val) => setForm({ ...form, cadence: val as GoalCadence })}
                          />
                        </div>
                        <div style={{ flex: 1 }}>
                          <Selector
                            label="Goal Type"
                            options={GOAL_TYPE_OPTIONS}
                            value={form.goal_type}
                            onChange={(val) => setForm({ ...form, goal_type: val as GoalType })}
                          />
                        </div>
                      </HStack>

                      {form.goal_type === "automated_metric" ? (
                        <Selector
                          label="Automated Metric Key"
                          options={METRIC_KEYS}
                          value={form.metric_key}
                          onChange={(val) => setForm({ ...form, metric_key: val })}
                        />
                      ) : (
                        <TextInput
                          label="Description (optional)"
                          placeholder="Notes or verification criteria"
                          value={form.description}
                          onChange={(val) => setForm({ ...form, description: val })}
                        />
                      )}

                      <HStack gap={3}>
                        <div style={{ flex: 1 }}>
                          <NumberInput
                            label="Target Value"
                            isRequired
                            min={0.1}
                            step={1}
                            value={form.target_value}
                            onChange={(val) => setForm({ ...form, target_value: val })}
                          />
                        </div>
                        <div style={{ flex: 1 }}>
                          <TextInput
                            label="Unit"
                            placeholder="clicks, prs, links"
                            value={form.unit}
                            onChange={(val) => setForm({ ...form, unit: val })}
                          />
                        </div>
                      </HStack>

                      <CheckboxInput
                        label="Recurring goal (auto-rollover when period ends)"
                        value={form.is_recurring}
                        onChange={(checked) => setForm({ ...form, is_recurring: checked })}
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
                        onClick={() => setShowCreate(false)}
                      />
                      <Button
                        type="submit"
                        variant="primary"
                        label="Save Goal"
                        isDisabled={!form.title.trim()}
                      />
                    </HStack>
                  </LayoutFooter>
                }
              />
            </form>
          </Dialog>

          {/* Confirm Delete Goal AlertDialog */}
          <AlertDialog
            isOpen={deleteGoalId !== null}
            onOpenChange={(open) => {
              if (!open) setDeleteGoalId(null);
            }}
            title="Delete Growth Goal?"
            description="This permanently removes the goal from OAS and future automated rollovers."
            actionLabel="Delete Goal"
            cancelLabel="Cancel"
            actionVariant="destructive"
            isActionLoading={busyAction === "delete_goal"}
            onAction={() => void confirmDelete()}
          />
        </LayoutContent>
      }
    />
  );
}
