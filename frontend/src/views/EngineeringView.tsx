import React, { useCallback, useEffect, useState } from "react";
import { GitPullRequest, Plus, RefreshCw, Target, Wrench } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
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
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, StackItem, VStack } from "@astryxdesign/core/Stack";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  BugReport,
  BugSeverity,
  BugStatus,
  CodebasePr,
  SyncStateItem,
} from "../api/client";
import { SyncFreshnessBar } from "../components/SyncFreshnessBar";
import { formatTime, StatusBadge } from "../components/ui";

const SOURCE_OPTIONS = [
  { value: "all", label: "Source: all" },
  { value: "gsc_anomaly", label: "gsc_anomaly" },
  { value: "ga4_anomaly", label: "ga4_anomaly" },
  { value: "seo_audit", label: "seo_audit" },
  { value: "github", label: "github" },
  { value: "hermes", label: "hermes" },
  { value: "manual", label: "manual" },
];

const SEVERITY_FILTER_OPTIONS = [
  { value: "all", label: "Severity: all" },
  { value: "critical", label: "critical" },
  { value: "high", label: "high" },
  { value: "medium", label: "medium" },
  { value: "low", label: "low" },
];

const BUG_SEVERITY_OPTIONS = [
  { value: "critical", label: "critical" },
  { value: "high", label: "high" },
  { value: "medium", label: "medium" },
  { value: "low", label: "low" },
];

const BUG_STATUS_OPTIONS = [
  { value: "open", label: "open" },
  { value: "triaged", label: "triaged" },
  { value: "in_progress", label: "in_progress" },
  { value: "pr_opened", label: "pr_opened" },
  { value: "resolved", label: "resolved" },
  { value: "wontfix", label: "wontfix" },
];

export function EngineeringView({
  onNotify,
  onNavigate,
  section = "all",
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  section?: "all" | "bugs" | "prs";
  embedded?: boolean;
}) {
  const [bugs, setBugs] = useState<BugReport[]>([]);
  const [prs, setPrs] = useState<CodebasePr[]>([]);
  const [maxPagesCap, setMaxPagesCap] = useState<number>(250);
  const [sourceFilter, setSourceFilter] = useState("all");
  const [severityFilter, setSeverityFilter] = useState("all");
  const [showNewBug, setShowNewBug] = useState(false);
  const [syncingGh, setSyncingGh] = useState<"normal" | "force" | null>(null);
  const [pushingAll, setPushingAll] = useState(false);
  const [autofixingBugId, setAutofixingBugId] = useState<number | null>(null);
  const [syncStates, setSyncStates] = useState<SyncStateItem[]>([]);

  const [bugForm, setBugForm] = useState<{
    title: string;
    description: string;
    severity: BugSeverity;
    affected_url: string;
    push_to_github: boolean;
  }>({
    title: "",
    description: "",
    severity: "medium",
    affected_url: "",
    push_to_github: false,
  });

  const load = useCallback(async () => {
    try {
      const [bRes, pRes, cfgRes, syncRes] = await Promise.all([
        api.listBugs({ source: sourceFilter, severity: severityFilter }),
        api.listPrs(),
        api.getConfig(),
        api.getSyncStatus(),
      ]);
      setBugs(bRes.bugs);
      setPrs(pRes.prs);
      setMaxPagesCap(cfgRes.max_pages_per_pr);
      setSyncStates(syncRes.states);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load engineering data", "error");
    }
  }, [sourceFilter, severityFilter, onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleCreateBug = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.createBug({
        title: bugForm.title,
        description: bugForm.description,
        severity: bugForm.severity,
        source: "manual",
        affected_url: bugForm.affected_url || null,
        push_to_github: bugForm.push_to_github,
      });
      setShowNewBug(false);
      setBugForm({
        title: "",
        description: "",
        severity: "medium",
        affected_url: "",
        push_to_github: false,
      });
      onNotify("Bug report created");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Bug creation failed", "error");
    }
  };

  const handlePushGithub = async (id: number) => {
    try {
      const res = await api.pushBugToGithub(id);
      onNotify(`Created GitHub Issue #${res.github_issue_number ?? ""}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Push to GitHub failed", "error");
    }
  };

  const handlePushAllOpenBugs = async () => {
    setPushingAll(true);
    try {
      const res = await api.pushOpenBugsToGithub({ autofix_label: true });
      onNotify(`Pushed ${String(res.count)} bug(s) to GitHub with antigravity-autofix`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Batch push to GitHub failed", "error");
    } finally {
      setPushingAll(false);
    }
  };

  const handleTriggerAutofix = async (id: number) => {
    setAutofixingBugId(id);
    try {
      const res = await api.triggerBugAutofix(id);
      const msg =
        res.mode === "issue_labeled"
          ? `Pushed Issue #${String(res.issue_number)} with antigravity-autofix (CI triggered)`
          : `Dispatched ${res.workflow} for Issue #${String(res.issue_number)}`;
      onNotify(msg);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to trigger Auto-Fix CI", "error");
    } finally {
      setAutofixingBugId(null);
    }
  };

  const handleLinkGoal = async (id: number) => {
    try {
      const g = await api.linkBugToGoal(id, "weekly");
      onNotify(`Linked bug #${id} to Goal #${g.id}`);
      onNavigate("goals");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to link goal", "error");
    }
  };

  const handleStatusChange = async (id: number, status: BugStatus) => {
    try {
      await api.updateBug(id, { status });
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to update bug status", "error");
    }
  };

  const handleSyncGithub = async (force = false) => {
    setSyncingGh(force ? "force" : "normal");
    try {
      const res = await api.syncGithub(force);
      if (res.skipped) {
        onNotify(
          `GitHub sync already fresh (${String(res.calls_saved_count ?? 0)} API calls saved). Click Force Sync GitHub for live check.`
        );
      } else if (res.synced === false) {
        onNotify(String(res.reason ?? "GitHub not configured"), "error");
      } else if (res.not_modified) {
        onNotify("GitHub unchanged (304 Not Modified — 0 rate-limit points used)");
      } else {
        onNotify(
          `Synced GitHub: +${String(res.issues_created ?? 0)} issues, +${String(res.prs_created ?? 0)} PRs (${String(res.bugs_resolved ?? 0)} bugs resolved)`
        );
      }
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "GitHub sync failed", "error");
    } finally {
      setSyncingGh(null);
    }
  };

  const githubSyncState = syncStates.find((s) => s.resource_key.startsWith("github:")) ?? null;

  const engActions = (
    <HStack gap={2} align="center" wrap="wrap">
      {section !== "prs" && (
        <>
          <Button
            variant="secondary"
            size="sm"
            label={pushingAll ? "Pushing..." : "Push Unsynced Bugs"}
            isDisabled={pushingAll}
            onClick={() => void handlePushAllOpenBugs()}
          />
          <Button
            variant="primary"
            size="sm"
            icon={<Plus className="w-3.5 h-3.5" />}
            label="New Bug"
            onClick={() => setShowNewBug(true)}
          />
        </>
      )}
      <Button
        variant="ghost"
        size="sm"
        isIconOnly
        label="Refresh engineering view"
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
                <Heading level={1}>Engineering Bugs &amp; Codebase PRs</Heading>
                <Text type="supporting" color="secondary">
                  Unified GSC/GA4 anomalies, synced GitHub Issues, Hermes findings, and Updater PR tracking
                </Text>
              </VStack>
              {engActions}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={5}>
            {embedded && <HStack justify="end">{engActions}</HStack>}
            {/* Bug Reports Queue */}
            {(section === "all" || section === "bugs") && (
            <Card padding={5} elevation="low">
              <VStack gap={4}>
                <HStack justify="between" align="center" gap={3} wrap="wrap">
                  <VStack gap={0.5}>
                    <Heading level={3}>Unified Bug Reports &amp; SEO Anomaly Queue</Heading>
                    <Text type="supporting" color="secondary">
                      Combines GSC/GA4 anomalies, synced GitHub Issues, Hermes findings, and manual tasks
                    </Text>
                  </VStack>
                  <HStack gap={2} align="center" wrap="wrap">
                    <Selector
                      label="Filter source"
                      isLabelHidden
                      size="sm"
                      width={165}
                      options={SOURCE_OPTIONS}
                      value={sourceFilter}
                      onChange={(val) => setSourceFilter(val)}
                    />
                    <Selector
                      label="Filter severity"
                      isLabelHidden
                      size="sm"
                      width={150}
                      options={SEVERITY_FILTER_OPTIONS}
                      value={severityFilter}
                      onChange={(val) => setSeverityFilter(val)}
                    />
                  </HStack>
                </HStack>

                <Divider />

                <VStack gap={3}>
                  {bugs.map((b, idx) => (
                    <VStack key={b.id} gap={3}>
                      {idx > 0 && <Divider />}
                      <HStack justify="between" align="start" gap={4} wrap="wrap">
                        <StackItem size="fill" className="min-w-72">
                          <VStack gap={1.5}>
                            <HStack gap={2} align="center" wrap="wrap">
                              <Text type="label" hasTabularNumbers>
                                #{b.id} {b.title}
                              </Text>
                              <StatusBadge value={b.severity} />
                              <StatusBadge value={b.status} />
                              <Badge variant="neutral" label={b.source} />
                            </HStack>
                            <Text type="supporting" color="secondary">
                              {b.description}
                            </Text>
                            {b.affected_url && <Text type="code">{b.affected_url}</Text>}
                          </VStack>
                        </StackItem>

                        <HStack gap={2} align="center" wrap="wrap">
                          <Selector
                            label={`Status for bug ${b.id}`}
                            isLabelHidden
                            size="sm"
                            width={140}
                            options={BUG_STATUS_OPTIONS}
                            value={b.status}
                            onChange={(val) => void handleStatusChange(b.id, val as BugStatus)}
                          />
                          {b.github_issue_url ? (
                            <Link href={b.github_issue_url} isExternalLink>
                              GH #{b.github_issue_number}
                            </Link>
                          ) : (
                            <Button
                              variant="secondary"
                              size="sm"
                              label="Push to GitHub Issue"
                              onClick={() => void handlePushGithub(b.id)}
                            />
                          )}
                          {b.linked_pr_url && b.linked_pr_number && (
                            <Link href={b.linked_pr_url} isExternalLink>
                              PR #{b.linked_pr_number}
                            </Link>
                          )}
                          {b.status !== "resolved" && b.status !== "wontfix" && (
                            <Button
                              variant="secondary"
                              size="sm"
                              icon={<Wrench className="w-3.5 h-3.5" />}
                              label={autofixingBugId === b.id ? "Dispatching..." : "Auto-Fix"}
                              isDisabled={autofixingBugId === b.id}
                              onClick={() => void handleTriggerAutofix(b.id)}
                            />
                          )}
                          <Button
                            variant="secondary"
                            size="sm"
                            icon={<Target className="w-3.5 h-3.5" />}
                            label="Link to Goal"
                            onClick={() => void handleLinkGoal(b.id)}
                          />
                        </HStack>
                      </HStack>
                    </VStack>
                  ))}
                  {bugs.length === 0 && (
                    <EmptyState
                      title="No bug reports match the current filters"
                      isCompact
                    />
                  )}
                </VStack>
              </VStack>
            </Card>
            )}

            {/* Codebase PRs */}
            {(section === "all" || section === "prs") && (
            <Card padding={5} elevation="low">
              <VStack gap={4}>
                <HStack justify="between" align="center" gap={3} wrap="wrap">
                  <VStack gap={0.5}>
                    <Heading level={3}>Codebase PRs (OAS Updater &amp; GitHub Sync)</Heading>
                    <Text type="supporting" color="secondary">
                      Tracks programmatic PRs against guardrail page cap ({maxPagesCap} pages/PR) and GitHub merge state
                    </Text>
                  </VStack>
                  <HStack gap={2} align="center" wrap="wrap">
                    <SyncFreshnessBar
                      state={githubSyncState}
                      onForceSync={() => void handleSyncGithub(true)}
                      syncing={syncingGh === "force"}
                      forceLabel="Force Sync GitHub"
                      disabled={syncingGh !== null}
                    />
                    <Button
                      variant="primary"
                      size="sm"
                      isLoading={syncingGh === "normal"}
                      isDisabled={syncingGh !== null}
                      icon={<RefreshCw className="w-3.5 h-3.5" />}
                      label={syncingGh === "normal" ? "Syncing GitHub..." : "Sync GitHub"}
                      onClick={() => void handleSyncGithub(false)}
                    />
                  </HStack>
                </HStack>

                <ScrollableArea axis="inline" label="Codebase pull requests table">
                  <Table density="compact" dividers="rows" hasHover>
                    <TableHeader>
                      <TableRow isHeaderRow>
                        <TableHeaderCell>PR</TableHeaderCell>
                        <TableHeaderCell>Branch &amp; Source</TableHeaderCell>
                        <TableHeaderCell>Status</TableHeaderCell>
                        <TableHeaderCell>Pages / Cap</TableHeaderCell>
                        <TableHeaderCell>Goal</TableHeaderCell>
                        <TableHeaderCell>SEO Lift</TableHeaderCell>
                        <TableHeaderCell>Merged</TableHeaderCell>
                        <TableHeaderCell>Link</TableHeaderCell>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {prs.map((pr) => (
                        <TableRow key={pr.id}>
                          <TableCell>
                            <HStack gap={1.5} align="center">
                              <GitPullRequest className="w-3.5 h-3.5 shrink-0" />
                              <Text type="label" hasTabularNumbers>
                                #{pr.pr_number} {pr.title}
                              </Text>
                            </HStack>
                          </TableCell>
                          <TableCell>
                            <HStack gap={1.5} align="center" wrap="wrap">
                              <Text type="code" color="secondary">
                                {pr.branch_name} ({pr.source})
                              </Text>
                              {pr.source === "github_awesome" && (
                                <Badge variant="purple" label="External OSS PR" />
                              )}
                            </HStack>
                          </TableCell>
                          <TableCell>
                            <StatusBadge value={pr.status} />
                          </TableCell>
                          <TableCell>
                            <Text type="code" hasTabularNumbers>
                              {pr.changed_pages_count} / {maxPagesCap}
                            </Text>
                          </TableCell>
                          <TableCell>
                            <Text type="code" hasTabularNumbers>
                              {pr.linked_goal_id ? `#${pr.linked_goal_id}` : "-"}
                            </Text>
                          </TableCell>
                          <TableCell>
                            {pr.seo_lift ? (
                              <HStack gap={1} align="center" wrap="wrap">
                                <StatusBadge value={pr.seo_lift.status} />
                                {pr.seo_lift.d28_click_delta != null ? (
                                  <Badge
                                    variant={pr.seo_lift.d28_click_delta >= 0 ? "success" : "error"}
                                    label={`+28d: ${pr.seo_lift.d28_click_delta >= 0 ? "+" : ""}${pr.seo_lift.d28_click_delta} clk`}
                                  />
                                ) : pr.seo_lift.d14_click_delta != null ? (
                                  <Badge
                                    variant={pr.seo_lift.d14_click_delta >= 0 ? "success" : "error"}
                                    label={`+14d: ${pr.seo_lift.d14_click_delta >= 0 ? "+" : ""}${pr.seo_lift.d14_click_delta} clk`}
                                  />
                                ) : null}
                              </HStack>
                            ) : (
                              <Text type="supporting" color="secondary">-</Text>
                            )}
                          </TableCell>
                          <TableCell>
                            <Text type="supporting" color="secondary" hasTabularNumbers>
                              {formatTime(pr.merged_at)}
                            </Text>
                          </TableCell>
                          <TableCell>
                            <Link href={pr.github_url} isExternalLink>
                              GitHub
                            </Link>
                          </TableCell>
                        </TableRow>
                      ))}
                      {prs.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={8}>
                            <EmptyState
                              title="No PRs tracked yet"
                              description='Click "Sync GitHub" or run Updater PR creation.'
                              isCompact
                            />
                          </TableCell>
                        </TableRow>
                      )}
                    </TableBody>
                  </Table>
                </ScrollableArea>
              </VStack>
            </Card>
            )}
          </VStack>

          {/* New Bug Dialog */}
          <Dialog
            isOpen={showNewBug}
            onOpenChange={setShowNewBug}
            width={560}
            purpose="form"
            padding={0}
          >
            <form onSubmit={(e) => void handleCreateBug(e)}>
              <Layout
                height="auto"
                header={
                  <DialogHeader
                    title="New Bug / SEO Task"
                    subtitle="Log a bug report or optional immediate GitHub Issue"
                    onOpenChange={setShowNewBug}
                    hasDivider
                  />
                }
                content={
                  <LayoutContent padding={4}>
                    <FormLayout>
                      <TextInput
                        label="Bug / SEO Issue Title"
                        isRequired
                        placeholder="Canonical tag missing on /torque-converter"
                        value={bugForm.title}
                        onChange={(val) => setBugForm({ ...bugForm, title: val })}
                      />
                      <Selector
                        label="Severity"
                        options={BUG_SEVERITY_OPTIONS}
                        value={bugForm.severity}
                        onChange={(val) =>
                          setBugForm({ ...bugForm, severity: val as BugSeverity })
                        }
                      />
                      <TextInput
                        label="Affected URL (optional)"
                        type="url"
                        placeholder="https://toolbox24.org/json-formatter"
                        value={bugForm.affected_url}
                        onChange={(val) => setBugForm({ ...bugForm, affected_url: val })}
                      />
                      <TextArea
                        label="Issue Details & Reproduction Steps"
                        isRequired
                        rows={4}
                        placeholder="Observed behavior, evidence, and expected fix..."
                        value={bugForm.description}
                        onChange={(val) => setBugForm({ ...bugForm, description: val })}
                      />
                      <CheckboxInput
                        label="Push directly to GitHub Issue"
                        value={bugForm.push_to_github}
                        onChange={(checked) => setBugForm({ ...bugForm, push_to_github: checked })}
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
                        onClick={() => setShowNewBug(false)}
                      />
                      <Button
                        type="submit"
                        variant="primary"
                        label="Save Bug"
                        isDisabled={!bugForm.title.trim() || !bugForm.description.trim()}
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
