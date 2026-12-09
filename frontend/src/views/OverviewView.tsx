import { useCallback, useEffect, useState } from "react";
import { ArrowRight, RefreshCw } from "lucide-react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { ListItem } from "@astryxdesign/core/List";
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

  const kpis: Array<{
    label: string;
    value: string | number;
    hint: string;
    color?: "primary" | "secondary" | "accent";
    target?: string;
  }> = [
    {
      label: "Live Backlinks",
      value: totalLiveBacklinks,
      hint: `${funnelTotals?.verified_live ?? 0} funnel · ${current.links_won} outreach`,
      color: "primary",
      target: "backlinks",
    },
    {
      label: "Target Domains",
      value: domainSummary?.total_domains ?? 0,
      hint: `${domainSummary?.domains_with_live_links ?? 0} with live links`,
      target: "domains",
    },
    {
      label: "Saved Profiles",
      value: vaultSummary?.total ?? 0,
      hint: `${vaultSummary?.live_verified ?? 0} live · ${unverifiedProfiles} unverified`,
      target: "vault",
    },
    {
      label: "Needs Handoff",
      value: pending_actions.backlink_needs_human ?? 0,
      hint: "CAPTCHA / human sign-off",
      color: (pending_actions.backlink_needs_human ?? 0) > 0 ? "accent" : "primary",
      target: "backlinks?preset=needs_human",
    },
    {
      label: "Pending Review",
      value:
        (pending_actions.drafts_awaiting_approval ?? 0) +
        (pending_actions.backlink_pending_approval ?? 0),
      hint: `${pending_actions.drafts_awaiting_approval} drafts · ${pending_actions.backlink_pending_approval ?? 0} actions`,
      target: "backlinks?preset=pending_approval",
    },
    {
      label: "7d Bounce Rate",
      value: `${bouncePct}%`,
      hint: `${current.emails_sent} sent · ${current.replies_received} replies`,
      color: bouncePct >= 5 ? "accent" : "primary",
      target: "settings?tile=deliverability",
    },
  ];

  const attentionItems = [
    {
      label: "CAPTCHA / Human Handoffs",
      desc: "Funnel runs paused waiting for interactive browser or credential sign-off",
      count: pending_actions.backlink_needs_human ?? 0,
      variant: (pending_actions.backlink_needs_human ?? 0) > 0 ? ("warning" as const) : ("neutral" as const),
      target: "backlinks?preset=needs_human",
    },
    {
      label: "Unverified Profiles in Vault",
      desc: "Newly created directory/portal logins waiting for manual or live link verification",
      count: unverifiedProfiles,
      variant: unverifiedProfiles > 0 ? ("warning" as const) : ("neutral" as const),
      target: "vault?status=unverified",
    },
    {
      label: "Backlink Actions Pending Approval",
      desc: "Queued directory, form, GitHub PR, or syndication submissions",
      count: pending_actions.backlink_pending_approval ?? 0,
      variant:
        (pending_actions.backlink_pending_approval ?? 0) > 0 ? ("info" as const) : ("neutral" as const),
      target: "backlinks?preset=pending_approval",
    },
    {
      label: "Email Drafts Awaiting Approval",
      desc: "Broken-link, follow-up, and attribution outreach awaiting Tier-1 sign-off",
      count: pending_actions.drafts_awaiting_approval,
      variant:
        pending_actions.drafts_awaiting_approval > 0 ? ("warning" as const) : ("neutral" as const),
      target: "backlinks?subtab=drafts",
    },
    {
      label: "Unhandled Inbox Replies",
      desc: "Incoming prospect replies ready for triage",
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
                Daily growth briefing across target domains, all 10 backlink funnels, saved profiles, and goals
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
                label="Open Domains"
                onClick={() => onNavigate("domains")}
              />
            </HStack>
          </HStack>
        </LayoutHeader>
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={5}>
            {/* Top KPI Strip */}
            <Grid columns={{ minWidth: 185, max: 6 }} gap={3}>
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
                        Actionable queues across all funnels, profiles, and replies
                      </Text>
                    </VStack>
                    <Button
                      variant="secondary"
                      size="sm"
                      label="Backlink Studio"
                      onClick={() => onNavigate("backlinks")}
                    />
                  </HStack>
                  <Divider />
                  <VStack gap={1.5}>
                    {attentionItems.map((item) => (
                      <ListItem
                        key={item.label}
                        label={item.label}
                        description={item.desc}
                        endContent={
                          <HStack gap={1.5} align="center">
                            <Badge variant={item.variant} label={String(item.count)} />
                            <Icon icon={ArrowRight} size="xsm" />
                          </HStack>
                        }
                        onClick={() => onNavigate(item.target)}
                      />
                    ))}
                  </VStack>
                </VStack>
              </Card>

              <Card padding={5} elevation="low">
                <VStack gap={3}>
                  <HStack justify="between" align="center" gap={2} wrap="wrap">
                    <VStack gap={0.5}>
                      <Heading level={3}>Daily Goals Progress</Heading>
                      <Text type="supporting" color="secondary">
                        Active daily KPIs and sprint targets
                      </Text>
                    </VStack>
                    <Button
                      variant="secondary"
                      size="sm"
                      label="Goals & Code"
                      onClick={() => onNavigate("goals")}
                    />
                  </HStack>
                  <Divider />
                  {loadingGoals ? (
                    <LoadingState text="Loading daily goals..." />
                  ) : dailyGoals.length === 0 ? (
                    <EmptyState
                      title="No Active Daily Goals"
                      description="Create daily targets in Goals & Code to track execution progress here."
                      isCompact
                      actions={
                        <Button
                          variant="primary"
                          size="sm"
                          label="Configure Goals"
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
                      <Heading level={3}>Multi-Funnel &amp; Outreach Activity (7d)</Heading>
                      <Text type="supporting" color="secondary">
                        Email sequences combined with automated/interactive funnel submissions
                      </Text>
                    </VStack>
                    <Badge variant="neutral" label="7d Window" />
                  </HStack>
                  <Divider />
                  <ResponsiveContainer width="100%" height={220}>
                    <BarChart data={funnelChartData} margin={{ top: 8, right: 12, left: -16, bottom: 2 }}>
                      <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                      <XAxis dataKey="stage" tick={{ fontSize: 11 }} />
                      <YAxis allowDecimals={false} tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Bar dataKey="count" fill="var(--color-accent, #18181b)" radius={[6, 6, 0, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                </VStack>
              </Card>

              <Card padding={5} elevation="low">
                <VStack gap={3}>
                  <HStack justify="between" align="center" wrap="wrap">
                    <VStack gap={0.5}>
                      <Heading level={3}>Funnel Coverage &amp; Workspace Quotas</Heading>
                      <Text type="supporting" color="secondary">
                        Top backlink channels and rolling 24h mailbox utilization
                      </Text>
                    </VStack>
                    <Link onClick={() => onNavigate("settings?tile=workspaces")}>
                      Manage Workspaces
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
                              {funnelKey}
                            </Text>
                            <HStack gap={1.5} align="center">
                              <Badge variant="neutral" label={`${counts.total ?? 0} total`} />
                              <Badge variant="success" label={`${counts.verified_live ?? 0} live`} />
                            </HStack>
                          </HStack>
                        );
                      })}
                    </VStack>
                  )}
                  <Divider />
                  {workspaces.length === 0 ? (
                    <Text type="supporting" color="secondary">
                      No Google Workspace accounts connected. Connect accounts in Settings → Workspaces.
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

            {/* Compact Read-Only System Health Strip */}
            <Card padding={4} elevation="low">
              <HStack justify="between" align="center" gap={3} wrap="wrap">
                <HStack gap={3} align="center" wrap="wrap">
                  <Text type="label">Health Strip</Text>
                  <StatusIndicator
                    variant={components.primary_db === "ok" ? "success" : "error"}
                    text={`DB: ${components.primary_db === "ok" ? "OK" : String(components.primary_db)}`}
                  />
                  <Badge variant="neutral" label={`Redis: ${String(components.redis ?? "unknown")}`} />
                  <Badge variant="neutral" label={`Workers: ${String(components.active_workers ?? 0)}`} />
                  <Badge
                    variant={lycheeComp?.available ? "success" : "warning"}
                    label={`Links: ${lycheeComp?.available ? "Lychee" : "SafeHttp"}`}
                  />
                  <Badge
                    variant={browserUseComp?.available && browserUseComp?.enabled ? "success" : "neutral"}
                    label={`Browser-Use: ${browserUseComp?.enabled ? "On" : "Off"}`}
                  />
                  <Badge
                    variant={gitComp?.ready ? "success" : "neutral"}
                    label={`Git Repo: ${gitComp?.ready ? "Ready" : "Check"}`}
                  />
                  {verifierStatus && (
                    <Badge
                      variant="info"
                      label={`Verify API: ${verifierStatus.daily_quota.used}/${verifierStatus.daily_quota.limit}`}
                    />
                  )}
                  <Badge variant="neutral" label={`Autonomy: ${controls.autonomy_tier}`} />
                </HStack>
                <Button
                  variant="ghost"
                  size="sm"
                  label="All Controls in Settings"
                  onClick={() => onNavigate("settings?tile=system")}
                />
              </HStack>
            </Card>
          </VStack>
        </LayoutContent>
      }
    />
  );
}
