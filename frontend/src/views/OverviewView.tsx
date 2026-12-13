import { useCallback, useEffect, useState } from "react";
import { ArrowRight, RefreshCw } from "lucide-react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Collapsible } from "@astryxdesign/core/Collapsible";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { List, ListItem } from "@astryxdesign/core/List";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import {
  api,
  GrowthGoal,
  OverviewResponse,
  VerifierStatusResponse,
} from "../api/client";
import { LoadingState, StatusIndicator } from "../components/ui";
import { formatFunnelLabel } from "../utils/plainLabels";

export function OverviewView({
  overview,
  verifierStatus,
  onNavigate,
  onRefresh,
  onNotify,
}: {
  overview: OverviewResponse | null;
  verifierStatus?: VerifierStatusResponse | null;
  onNavigate: (tab: string) => void;
  onRefresh: () => void;
  onNotify?: (msg: string, kind?: "info" | "error") => void;
}) {
  const [dailyGoals, setDailyGoals] = useState<GrowthGoal[]>([]);
  const [loadingGoals, setLoadingGoals] = useState(true);

  const loadGoals = useCallback(async () => {
    setLoadingGoals(true);
    try {
      const res = await api.listGoals({ cadence: "daily", status: "active", limit: 6 });
      setDailyGoals(res.goals ?? []);
    } catch {
      // Non-fatal on briefing load
    } finally {
      setLoadingGoals(false);
    }
  }, []);

  useEffect(() => {
    void loadGoals();
  }, [loadGoals]);

  if (!overview) {
    return <LoadingState text="Loading daily growth briefing..." />;
  }

  const { current, pending_actions, controls, components, workspaces } = overview;
  const funnelTotals = overview.backlink_funnels?.totals;
  const domainSummary = overview.domain_summary;
  const vaultSummary = overview.vault_summary;
  const unverifiedProfiles =
    pending_actions.unverified_profiles ?? vaultSummary?.unverified ?? 0;
  const totalLiveBacklinks = (funnelTotals?.verified_live ?? 0) + (current.links_won ?? 0);
  const bouncePct = Number((current.bounce_rate * 100).toFixed(1));

  const funnelChartData = [
    { stage: "Drafts", count: current.drafts_created },
    { stage: "Sent", count: current.emails_sent },
    { stage: "Replies", count: current.replies_received },
    { stage: "Email Wins", count: current.links_won },
    { stage: "Submitted", count: funnelTotals?.submitted ?? 0 },
    { stage: "Live Verified", count: funnelTotals?.verified_live ?? 0 },
  ];

  const needsHumanCount = pending_actions.backlink_needs_human ?? 0;

  const kpis: Array<{
    label: string;
    value: string | number;
    hint: string;
    color?: "primary" | "secondary" | "accent";
    target?: string;
  }> = [
    {
      label: "Live Links Earned",
      value: totalLiveBacklinks,
      hint: `${funnelTotals?.verified_live ?? 0} channel · ${current.links_won} email`,
      color: "primary",
      target: "backlinks",
    },
    {
      label: "Needs Your Help",
      value: needsHumanCount,
      hint: "Sign-ins or security checks",
      color: needsHumanCount > 0 ? "accent" : "primary",
      target: "human-tasks",
    },
    {
      label: "Waiting for Approval",
      value:
        (pending_actions.drafts_awaiting_approval ?? 0) +
        (pending_actions.backlink_pending_approval ?? 0),
      hint: `${pending_actions.drafts_awaiting_approval} emails · ${pending_actions.backlink_pending_approval ?? 0} link tasks`,
      target: "backlinks?preset=pending_approval",
    },
    {
      label: "Websites Tracked",
      value: domainSummary?.total_domains ?? 0,
      hint: `${domainSummary?.domains_with_live_links ?? 0} live · ${bouncePct}% 7d bounce`,
      color: bouncePct >= 5 ? "accent" : "primary",
      target: "domains",
    },
  ];

  const attentionItems = [
    {
      label: "Guided Human Tasks",
      desc: "Websites paused for sign-in, security checks (CAPTCHA), or confirmation — with step-by-step instructions.",
      count: needsHumanCount,
      variant: needsHumanCount > 0 ? ("warning" as const) : ("neutral" as const),
      target: "human-tasks",
    },
    {
      label: "Saved Logins to Double-Check",
      desc: "Accounts created recently that are waiting for a quick live check.",
      count: unverifiedProfiles,
      variant: unverifiedProfiles > 0 ? ("warning" as const) : ("neutral" as const),
      target: "vault?status=unverified",
    },
    {
      label: "Link Tasks Waiting Approval",
      desc: "Prepared directory, profile, and listing submissions ready for you to review.",
      count: pending_actions.backlink_pending_approval ?? 0,
      variant:
        (pending_actions.backlink_pending_approval ?? 0) > 0 ? ("info" as const) : ("neutral" as const),
      target: "backlinks?preset=pending_approval",
    },
    {
      label: "Outreach Emails to Approve",
      desc: "Prepared email drafts waiting for your OK before sending.",
      count: pending_actions.drafts_awaiting_approval,
      variant:
        pending_actions.drafts_awaiting_approval > 0 ? ("warning" as const) : ("neutral" as const),
      target: "backlinks?subtab=drafts",
    },
    {
      label: "Unread Inbox Replies",
      desc: "Replies from websites ready for your response.",
      count: pending_actions.unhandled_replies,
      variant: pending_actions.unhandled_replies > 0 ? ("info" as const) : ("neutral" as const),
      target: "inbox?subtab=replies",
    },
  ];

  const byFunnel = overview.backlink_funnels?.by_funnel ?? {};
  const funnelRows = Object.entries(byFunnel).slice(0, 6);

  const lycheeComp =
    components.lychee && typeof components.lychee === "object"
      ? (components.lychee as Record<string, unknown>)
      : null;
  const browserUseComp =
    components.browser_use && typeof components.browser_use === "object"
      ? (components.browser_use as Record<string, unknown>)
      : null;
  const gitComp =
    components.git_repo && typeof components.git_repo === "object"
      ? (components.git_repo as Record<string, unknown>)
      : null;

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        <LayoutHeader hasDivider>
          <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={1}>Dashboard</Heading>
              <Text type="supporting" color="secondary">
                Daily summary of your websites, links earned, saved logins, and tasks needing your help
              </Text>
            </VStack>
            <HStack gap={2} align="center" wrap="wrap">
              <Button
                variant="secondary"
                size="sm"
                icon={<Icon icon={RefreshCw} size="xsm" />}
                label="Refresh"
                onClick={() => {
                  onRefresh();
                  void loadGoals();
                  onNotify?.("Dashboard refreshed");
                }}
              />
              <Button
                variant="primary"
                size="sm"
                label={needsHumanCount > 0 ? `Open Human Tasks (${needsHumanCount})` : "Open Websites"}
                onClick={() => onNavigate(needsHumanCount > 0 ? "human-tasks" : "domains")}
              />
            </HStack>
          </HStack>
        </LayoutHeader>
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={5}>
            {needsHumanCount > 0 && (
              <Banner
                status="warning"
                container="card"
                title={`${needsHumanCount} website ${needsHumanCount === 1 ? "task needs" : "tasks need"} your help to finish`}
                description="Sign in, pass a quick security check, or confirm the live link using the step-by-step guide so OAS can finish the rest automatically."
                endContent={
                  <Button
                    variant="primary"
                    size="sm"
                    label="Start Guided Walkthrough"
                    onClick={() => onNavigate("human-tasks")}
                  />
                }
              />
            )}

            {/* Top Summary Metrics */}
            <Grid columns={{ minWidth: 190, max: 4 }} gap={3}>
              {kpis.map((kpi) => (
                <Card key={kpi.label} padding={4} elevation="low">
                  <VStack gap={1}>
                    <HStack justify="between" align="center">
                      <Text type="supporting" color="secondary">
                        {kpi.label}
                      </Text>
                      {kpi.target && (
                        <Link onClick={() => onNavigate(kpi.target!)}>Open</Link>
                      )}
                    </HStack>
                    <Text
                      type="display-2"
                      weight="bold"
                      color={kpi.color ?? "primary"}
                      hasTabularNumbers
                    >
                      {kpi.value}
                    </Text>
                    <Text type="supporting" color="secondary">
                      {kpi.hint}
                    </Text>
                  </VStack>
                </Card>
              ))}
            </Grid>

            {/* Attention Queue + Daily Goals */}
            <Grid columns={{ minWidth: 340, max: 2 }} gap={5}>
              <Card padding={5} elevation="low">
                <VStack gap={3}>
                  <HStack justify="between" align="center" gap={2} wrap="wrap">
                    <VStack gap={0.5}>
                      <Heading level={3}>Needs Your Attention</Heading>
                      <Text type="supporting" color="secondary">
                        Tasks ready for your quick help or review
                      </Text>
                    </VStack>
                    <Button
                      variant="secondary"
                      size="sm"
                      label="Link Building"
                      onClick={() => onNavigate("backlinks")}
                    />
                  </HStack>
                  <Divider />
                  <List hasDividers density="balanced" edge="flush">
                    {attentionItems.map((item) => (
                      <ListItem
                        key={item.label}
                        align="first-line"
                        label={item.label}
                        description={
                          <Text type="supporting" color="secondary" textWrap="pretty">
                            {item.desc}
                          </Text>
                        }
                        endContent={
                          <HStack gap={1.5} align="center">
                            <Badge variant={item.variant} label={String(item.count)} />
                            <Icon icon={ArrowRight} size="xsm" />
                          </HStack>
                        }
                        onClick={() => onNavigate(item.target)}
                      />
                    ))}
                  </List>
                </VStack>
              </Card>

              <Card padding={5} elevation="low">
                <VStack gap={3}>
                  <HStack justify="between" align="center" gap={2} wrap="wrap">
                    <VStack gap={0.5}>
                      <Heading level={3}>Daily Goals Progress</Heading>
                      <Text type="supporting" color="secondary">
                        Today&apos;s active growth targets
                      </Text>
                    </VStack>
                    <Button
                      variant="secondary"
                      size="sm"
                      label="Goals & Site Fixes"
                      onClick={() => onNavigate("goals")}
                    />
                  </HStack>
                  <Divider />
                  {loadingGoals ? (
                    <LoadingState text="Loading daily goals..." />
                  ) : dailyGoals.length === 0 ? (
                    <EmptyState
                      title="No Active Daily Goals"
                      description="Create daily targets in Goals & Site Fixes to track progress here."
                      isCompact
                      actions={
                        <Button
                          variant="primary"
                          size="sm"
                          label="Set Up Goals"
                          onClick={() => onNavigate("goals")}
                        />
                      }
                    />
                  ) : (
                    <VStack gap={3}>
                      {dailyGoals.map((goal) => {
                        const targetVal = Math.max(1, goal.target_value || 1);
                        return (
                          <VStack key={goal.id} gap={1}>
                            <HStack justify="between" align="center" gap={2}>
                              <Text type="label">{goal.title}</Text>
                              <Badge
                                variant={goal.current_value >= targetVal ? "success" : "info"}
                                label={`${goal.current_value}/${targetVal}`}
                              />
                            </HStack>
                            <ProgressBar
                              label={goal.title}
                              isLabelHidden
                              value={Math.min(targetVal, goal.current_value)}
                              max={targetVal}
                              hasValueLabel
                              formatValueLabel={(v, m) => `${v} / ${m} ${goal.unit || ""}`.trim()}
                              variant={goal.current_value >= targetVal ? "success" : "accent"}
                            />
                          </VStack>
                        );
                      })}
                    </VStack>
                  )}
                </VStack>
              </Card>
            </Grid>

            {/* Activity Chart + Multi-Funnel Breakdown & Workspaces */}
            <Grid columns={{ minWidth: 340, max: 2 }} gap={5}>
              <Card padding={5} elevation="low">
                <VStack gap={3}>
                  <HStack justify="between" align="center" wrap="wrap">
                    <VStack gap={0.5}>
                      <Heading level={3}>Weekly Link &amp; Outreach Activity</Heading>
                      <Text type="supporting" color="secondary">
                        Email outreach combined with channel submissions over the last 7 days
                      </Text>
                    </VStack>
                    <Badge variant="neutral" label="Last 7 days" />
                  </HStack>
                  <Divider />
                  <ResponsiveContainer width="100%" height={220}>
                    <BarChart data={funnelChartData} margin={{ top: 8, right: 12, left: -16, bottom: 2 }}>
                      <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                      <XAxis dataKey="stage" tick={{ fontSize: 11 }} />
                      <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Bar dataKey="count" fill="var(--color-accent)" radius={[6, 6, 0, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                </VStack>
              </Card>

              <Card padding={5} elevation="low">
                <VStack gap={3}>
                  <HStack justify="between" align="center" wrap="wrap">
                    <VStack gap={0.5}>
                      <Heading level={3}>Top Channels &amp; Email Sending Limits</Heading>
                      <Text type="supporting" color="secondary">
                        Live links per channel and daily email capacity
                      </Text>
                    </VStack>
                    <Link onClick={() => onNavigate("settings?tile=workspaces")}>
                      Email Accounts
                    </Link>
                  </HStack>
                  <Divider />
                  {funnelRows.length > 0 && (
                    <VStack gap={1.5}>
                      {funnelRows.map(([funnelKey, countsRaw]) => {
                        const counts = (countsRaw ?? {}) as {
                          total?: number;
                          verified_live?: number;
                        };
                        return (
                          <HStack key={funnelKey} justify="between" align="center">
                            <Text type="supporting" color="secondary">
                              {formatFunnelLabel(funnelKey)}
                            </Text>
                            <Text type="supporting" weight="medium" hasTabularNumbers>
                              {counts.verified_live ?? 0} live · {counts.total ?? 0} total
                            </Text>
                          </HStack>
                        );
                      })}
                    </VStack>
                  )}
                  <Divider />
                  {workspaces.length === 0 ? (
                    <Text type="supporting" color="secondary">
                      No email accounts connected yet. Open Settings to connect Google Workspace.
                    </Text>
                  ) : (
                    <VStack gap={2}>
                      {workspaces.map((ws) => (
                        <VStack key={ws.label} gap={1}>
                          <HStack justify="between" align="center" gap={2}>
                            <Text type="label">
                              {ws.label} ({ws.domain})
                            </Text>
                            <Badge
                              variant={ws.status === "active" ? "success" : "warning"}
                              label={`${ws.sent_last_24h}/${ws.daily_cap} (24h)`}
                            />
                          </HStack>
                          <ProgressBar
                            label={`${ws.label} 24h quota`}
                            isLabelHidden
                            value={ws.sent_last_24h}
                            max={Math.max(1, ws.daily_cap)}
                            variant={ws.sent_last_24h >= ws.daily_cap ? "warning" : "accent"}
                          />
                        </VStack>
                      ))}
                    </VStack>
                  )}
                </VStack>
              </Card>
            </Grid>

            {/* Quiet System Status Summary */}
            <Card padding={4} elevation="low">
              <VStack gap={3}>
                <HStack justify="between" align="center" gap={3} wrap="wrap">
                  <HStack gap={4} align="center" wrap="wrap">
                    <Text type="label">System Status</Text>
                    <StatusIndicator
                      variant={components.primary_db === "ok" ? "success" : "error"}
                      text={components.primary_db === "ok" ? "All core systems ready" : "Check system health"}
                    />
                    <StatusIndicator
                      variant={browserUseComp?.enabled ? "success" : "neutral"}
                      text={`Browser assistant: ${browserUseComp?.enabled ? "Ready" : "Paused"}`}
                    />
                    <Text type="supporting" color="secondary" hasTabularNumbers>
                      {String(components.active_workers ?? 0)} background task(s) running
                    </Text>
                  </HStack>
                  <Button
                    variant="ghost"
                    size="sm"
                    label="Open System Settings"
                    onClick={() => onNavigate("settings?tile=system")}
                  />
                </HStack>
                <Collapsible
                  trigger={<Text type="supporting" color="secondary">Technical details</Text>}
                  defaultIsOpen={false}
                >
                  <MetadataList columns="multi" orientation="horizontal">
                    <MetadataListItem label="Database">{String(components.primary_db)}</MetadataListItem>
                    <MetadataListItem label="Queue Cache">{String(components.redis ?? "unknown")}</MetadataListItem>
                    <MetadataListItem label="Workers">{String(components.active_workers ?? 0)}</MetadataListItem>
                    <MetadataListItem label="Link Checker">{lycheeComp?.available ? "Lychee" : "SafeHttp"}</MetadataListItem>
                    <MetadataListItem label="Code Repo">{gitComp?.ready ? "Connected" : "Needs setup"}</MetadataListItem>
                    <MetadataListItem label="Automation Mode">{controls.autonomy_tier}</MetadataListItem>
                    {verifierStatus && (
                      <MetadataListItem label="Email Verifier Quota">
                        {verifierStatus.daily_quota.used}/{verifierStatus.daily_quota.limit}
                      </MetadataListItem>
                    )}
                  </MetadataList>
                </Collapsible>
              </VStack>
            </Card>
          </VStack>
        </LayoutContent>
      }
    />
  );
}
