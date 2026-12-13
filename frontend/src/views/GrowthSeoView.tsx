import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Bug,
  Database,
  RefreshCw,
  Search,
  Settings2,
  Sparkles,
  TrendingUp,
} from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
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
  AnalyticsSourcesResponse,
  AnalyticsSummaryResponse,
  api,
  DailyMetricPoint,
  SeoPageOpportunity,
  SeoPrLiftItem,
  SyncStateItem,
} from "../api/client";
import { SyncFreshnessBar } from "../components/SyncFreshnessBar";
import { formatTime, StatusBadge } from "../components/ui";

type PageFilter = "all" | "striking_distance" | "low_ctr" | "index_issues";

function TrendChart({ series }: { series: DailyMetricPoint[] }) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  if (series.length === 0) {
    return (
      <EmptyState
        title="No GA4 or GSC Time-Series Data Yet"
        description='Choose an Account above and click "Load All Data in Account" or "Sync Selected".'
        isCompact
      />
    );
  }

  const width = 760;
  const height = 210;
  const padL = 44;
  const padR = 16;
  const padT = 16;
  const padB = 28;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const maxVal = Math.max(
    10,
    ...series.map((d) => Math.max(d.clicks || 0, d.sessions || 0))
  );
  const stepX = series.length > 1 ? plotW / (series.length - 1) : plotW;

  const xOf = (i: number) => (series.length === 1 ? padL + plotW / 2 : padL + i * stepX);
  const yOf = (val: number) => padT + plotH - (val / maxVal) * plotH;

  const clicksPath = series
    .map((d, i) => `${i === 0 ? "M" : "L"} ${xOf(i).toFixed(1)} ${yOf(d.clicks || 0).toFixed(1)}`)
    .join(" ");
  const sessionsPath = series
    .map((d, i) => `${i === 0 ? "M" : "L"} ${xOf(i).toFixed(1)} ${yOf(d.sessions || 0).toFixed(1)}`)
    .join(" ");

  const activePoint = hoverIdx !== null ? series[hoverIdx] : null;

  return (
    <VStack gap={2}>
      <HStack justify="between" align="center" wrap="wrap" gap={2}>
        <HStack gap={4} align="center">
          <HStack gap={1.5} align="center">
            <span
              style={{
                width: 12,
                height: 3,
                borderRadius: 2,
                backgroundColor: "var(--color-accent, #18181b)",
                display: "inline-block",
              }}
            />
            <Text type="supporting" color="secondary">
              GSC Clicks
            </Text>
          </HStack>
          <HStack gap={1.5} align="center">
            <span
              style={{
                width: 12,
                height: 3,
                borderRadius: 2,
                backgroundColor: "#059669",
                display: "inline-block",
              }}
            />
            <Text type="supporting" color="secondary">
              GA4 Sessions
            </Text>
          </HStack>
        </HStack>
        {activePoint && (
          <Badge
            variant="neutral"
            label={`${activePoint.date} · Clicks ${activePoint.clicks} · Impr ${activePoint.impressions} · Sessions ${activePoint.sessions} · Engaged ${activePoint.engaged_sessions}`}
          />
        )}
      </HStack>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="w-full h-56 overflow-visible select-none"
        onMouseLeave={() => setHoverIdx(null)}
      >
        {[0, 0.25, 0.5, 0.75, 1].map((t) => {
          const y = padT + plotH * (1 - t);
          const label = Math.round(maxVal * t);
          return (
            <g key={t}>
              <line
                x1={padL}
                y1={y}
                x2={width - padR}
                y2={y}
                stroke="var(--color-border-subtle, #d4d4d8)"
                strokeDasharray="3 3"
              />
              <text
                x={padL - 6}
                y={y + 3}
                textAnchor="end"
                fontSize="10"
                fill="var(--color-text-secondary, #71717a)"
              >
                {label}
              </text>
            </g>
          );
        })}

        <path d={sessionsPath} fill="none" stroke="#059669" strokeWidth="2.2" />
        <path
          d={clicksPath}
          fill="none"
          stroke="var(--color-accent, #18181b)"
          strokeWidth="2.2"
        />

        {series.map((d, i) => {
          const cx = xOf(i);
          const showLabel =
            series.length <= 10 ||
            i === 0 ||
            i === series.length - 1 ||
            i % Math.ceil(series.length / 6) === 0;
          return (
            <g key={d.date}>
              <circle
                cx={cx}
                cy={yOf(d.sessions || 0)}
                r={hoverIdx === i ? 4.5 : 2.5}
                fill="#059669"
              />
              <circle
                cx={cx}
                cy={yOf(d.clicks || 0)}
                r={hoverIdx === i ? 4.5 : 2.5}
                fill="var(--color-accent, #18181b)"
              />
              {showLabel && (
                <text
                  x={cx}
                  y={height - 6}
                  textAnchor="middle"
                  fontSize="10"
                  fill="var(--color-text-secondary, #71717a)"
                >
                  {d.date.slice(5)}
                </text>
              )}
              <rect
                x={cx - Math.max(8, stepX / 2)}
                y={padT}
                width={Math.max(16, stepX)}
                height={plotH}
                fill="transparent"
                onMouseEnter={() => setHoverIdx(i)}
              />
            </g>
          );
        })}
      </svg>
    </VStack>
  );
}

const DAYS_OPTIONS = [
  { value: "7", label: "Last 7 days" },
  { value: "14", label: "Last 14 days" },
  { value: "28", label: "Last 28 days" },
];

export function GrowthSeoView({
  onNotify,
  onNavigate,
  onOpenSeoAudit,
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  onOpenSeoAudit?: (url: string) => void;
  embedded?: boolean;
}) {
  const [days, setDays] = useState<number>(28);
  const [filter, setFilter] = useState<PageFilter>("all");
  const [summary, setSummary] = useState<AnalyticsSummaryResponse | null>(null);
  const [sources, setSources] = useState<AnalyticsSourcesResponse | null>(null);
  const [sourcesError, setSourcesError] = useState<string | null>(null);
  const [showControls, setShowControls] = useState(true);
  const [discovering, setDiscovering] = useState(false);

  // Display filter state (0 / "" means All Synced)
  const [viewAccountId, setViewAccountId] = useState<number>(0);
  const [viewGa4Id, setViewGa4Id] = useState<string>("");
  const [viewGscUrl, setViewGscUrl] = useState<string>("");

  // Action account + filter state
  const [actionAcctId, setActionAcctId] = useState<number>(0);
  const [ga4Input, setGa4Input] = useState("");
  const [gscInput, setGscInput] = useState("");

  const [pages, setPages] = useState<SeoPageOpportunity[]>([]);
  const [liftItems, setLiftItems] = useState<SeoPrLiftItem[]>([]);
  const [liftStatusFilter, setLiftStatusFilter] = useState<string>("all");
  const [evaluatingLift, setEvaluatingLift] = useState(false);
  const [syncingMode, setSyncingMode] = useState<"all" | "selected" | "force" | null>(null);
  const [creatingBugUrl, setCreatingBugUrl] = useState<string | null>(null);
  const [syncStates, setSyncStates] = useState<SyncStateItem[]>([]);

  const autoDiscoveredAcctRef = useRef<number | null>(null);

  const load = useCallback(async () => {
    const accountParam = viewAccountId > 0 ? viewAccountId : undefined;
    const ga4Param = viewGa4Id.trim() || undefined;
    const gscParam = viewGscUrl.trim() || undefined;

    const [sumRes, pagesRes, srcRes, syncRes, liftRes] = await Promise.allSettled([
      api.getAnalyticsSummary({
        days,
        account_id: accountParam,
        ga4_property_id: ga4Param,
        gsc_site_url: gscParam,
      }),
      api.listAnalyticsPages({
        filter,
        min_impressions: filter === "all" ? 0 : 300,
        account_id: accountParam,
        ga4_property_id: ga4Param,
        gsc_site_url: gscParam,
        limit: 100,
      }),
      api.getAnalyticsSources({ account_id: accountParam }),
      api.getSyncStatus(),
      api.listPrLift({ status: liftStatusFilter, limit: 50 }),
    ]);

    if (sumRes.status === "fulfilled") {
      setSummary(sumRes.value);
    } else {
      onNotify(
        sumRes.reason instanceof Error ? sumRes.reason.message : "Failed to load Growth & SEO metrics",
        "error"
      );
    }

    if (pagesRes.status === "fulfilled") {
      setPages(pagesRes.value.pages);
    }

    if (syncRes.status === "fulfilled") {
      setSyncStates(syncRes.value.states);
    }

    if (liftRes.status === "fulfilled") {
      setLiftItems(liftRes.value.items);
    }

    if (srcRes.status === "fulfilled") {
      const s = srcRes.value;
      setSourcesError(null);
      setSources((prev) => ({
        ...s,
        ga4_properties: s.ga4_properties.length > 0 ? s.ga4_properties : (prev?.ga4_properties ?? []),
        gsc_sites: s.gsc_sites.length > 0 ? s.gsc_sites : (prev?.gsc_sites ?? []),
      }));
      if (s.ops_accounts.length > 0) {
        const defaultAcct =
          s.bound_account_id ??
          s.ops_accounts.find((a) => a.status === "active")?.id ??
          s.ops_accounts[0].id;
        setActionAcctId((prev) => (prev === 0 ? defaultAcct : prev));
      }
      setGa4Input((prev) => prev || s.ga4_property_id || "");
      setGscInput((prev) => prev || s.gsc_site_url || "");
    } else {
      setSourcesError(
        srcRes.reason instanceof Error ? srcRes.reason.message : "Failed to query /analytics/sources"
      );
    }
  }, [days, filter, liftStatusFilter, viewAccountId, viewGa4Id, viewGscUrl, onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleDiscover = useCallback(
    async (targetAcctId?: number, silent = false, forceRefresh = false) => {
      const acct = targetAcctId ?? (viewAccountId || actionAcctId);
      if (!acct) return;
      setDiscovering(true);
      try {
        const res = await api.getAnalyticsSources({
          account_id: acct,
          discover: true,
          refresh: forceRefresh,
        });
        setSourcesError(null);
        setSources(res);
        const errMsgs = Object.entries(res.discovery_errors);
        if (!silent) {
          if (errMsgs.length > 0) {
            onNotify(
              `Discovered ${res.ga4_properties.length} GA4 & ${res.gsc_sites.length} GSC properties (${errMsgs.map(([k, v]) => `${k}: ${v}`).join("; ")})`,
              "error"
            );
          } else {
            onNotify(
              `Discovered ${res.ga4_properties.length} GA4 properties and ${res.gsc_sites.length} Search Console sites`
            );
          }
        }
      } catch (err) {
        if (!silent) {
          onNotify(err instanceof Error ? err.message : "Property discovery failed", "error");
        }
      } finally {
        setDiscovering(false);
      }
    },
    [viewAccountId, actionAcctId, onNotify]
  );

  useEffect(() => {
    const targetAcct = viewAccountId > 0 ? viewAccountId : actionAcctId;
    if (!targetAcct || !sources) return;
    const acctObj = sources.ops_accounts.find((a) => a.id === targetAcct);
    if (!acctObj || acctObj.status !== "active") return;
    if (!acctObj.has_analytics_scope && !acctObj.has_webmasters_scope) return;
    if (autoDiscoveredAcctRef.current === targetAcct) return;
    autoDiscoveredAcctRef.current = targetAcct;
    void handleDiscover(targetAcct, true);
  }, [viewAccountId, actionAcctId, sources, handleDiscover]);

  const ga4Options = useMemo(() => {
    const map = new Map<string, string>();
    for (const p of sources?.ga4_properties ?? []) {
      map.set(p.property_id, `${p.display_name} (${p.property_id})`);
    }
    for (const id of [
      ...(sources?.synced_scopes?.ga4_properties ?? []),
      ...(summary?.synced_scopes?.ga4_properties ?? []),
      sources?.ga4_property_id ?? "",
    ]) {
      if (id && !map.has(id)) {
        map.set(id, `GA4 Property ${id}`);
      }
    }
    return Array.from(map.entries()).map(([id, label]) => ({ id, label }));
  }, [sources, summary]);

  const gscOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const s of sources?.gsc_sites ?? []) {
      map.set(s.site_url, `${s.site_url} (${s.permission_level})`);
    }
    for (const url of [
      ...(sources?.synced_scopes?.gsc_sites ?? []),
      ...(summary?.synced_scopes?.gsc_sites ?? []),
      sources?.gsc_site_url ?? "",
    ]) {
      if (url && !map.has(url)) {
        map.set(url, url);
      }
    }
    return Array.from(map.entries()).map(([url, label]) => ({ url, label }));
  }, [sources, summary]);

  const handleAccountSelect = (nextAcctId: number) => {
    setViewAccountId(nextAcctId);
    if (nextAcctId > 0) {
      setActionAcctId(nextAcctId);
      autoDiscoveredAcctRef.current = null;
    }
  };

  const handleApplyManualDisplay = (e: React.FormEvent) => {
    e.preventDefault();
    setViewGa4Id(ga4Input.trim().replace(/^properties\//, ""));
    setViewGscUrl(gscInput.trim());
  };

  const handleLoadAllInAccount = async (force = false) => {
    const acct = viewAccountId || actionAcctId;
    if (!acct) {
      onNotify("Select or connect an active Workspace Ops account first", "error");
      return;
    }
    setSyncingMode(force ? "force" : "all");
    try {
      const res = await api.syncAnalytics({
        account_id: acct,
        sync_all_in_account: true,
        days_back: 14,
        inspect_limit: 20,
        force,
      });
      if (res.skipped) {
        onNotify(
          `Analytics already fresh (${String(res.calls_saved_count ?? 0)} API calls saved). Click Force Sync Now for live data.`
        );
      } else {
        const gscInfo = res.gsc as Record<string, unknown> | undefined;
        const ga4Info = res.ga4 as Record<string, unknown> | undefined;
        const gscCount = Number(gscInfo?.sites_count ?? (gscInfo?.skipped ? 0 : 1));
        const ga4Count = Number(ga4Info?.properties_count ?? (ga4Info?.skipped ? 0 : 1));
        const partialErrors = [
          ...(Array.isArray(ga4Info?.errors) ? (ga4Info.errors as string[]) : []),
          ...(Array.isArray(gscInfo?.errors) ? (gscInfo.errors as string[]) : []),
          ...(typeof ga4Info?.error === "string" ? [ga4Info.error] : []),
          ...(typeof gscInfo?.error === "string" ? [gscInfo.error] : []),
        ].filter(Boolean);
        onNotify(
          `Loaded all data in account: ${ga4Count} GA4 propert${ga4Count === 1 ? "y" : "ies"}, ${gscCount} GSC site${gscCount === 1 ? "" : "s"}`
        );
        if (partialErrors.length > 0) {
          onNotify(partialErrors[0], "error");
        }
        await handleDiscover(acct, true, force);
      }
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Account-wide analytics sync failed", "error");
    } finally {
      setSyncingMode(null);
    }
  };

  const handleSyncSelected = async (force = false) => {
    const acct = viewAccountId || actionAcctId;
    setSyncingMode(force ? "force" : "selected");
    try {
      const targetGa4 = ga4Input.trim() || viewGa4Id.trim();
      const targetGsc = gscInput.trim() || viewGscUrl.trim();
      const res = await api.syncAnalytics({
        account_id: acct || undefined,
        ga4_property_id: targetGa4 || undefined,
        gsc_site_url: targetGsc || undefined,
        sync_all_in_account: force && !targetGa4 && !targetGsc,
        days_back: 5,
        inspect_limit: 20,
        force,
      });
      if (res.skipped) {
        onNotify(
          `Analytics already fresh (${String(res.calls_saved_count ?? 0)} API calls saved). Click Force Sync Now for live data.`
        );
      } else if (res.synced === false) {
        setShowControls(true);
        onNotify(
          "Select/enter a GA4 Property ID or GSC Site URL, or click 'Load All Data in Account'",
          "error"
        );
      } else {
        const gscInfo = res.gsc as Record<string, unknown> | undefined;
        const ga4Info = res.ga4 as Record<string, unknown> | undefined;
        const anomalies = Array.isArray(res.anomalies_created) ? res.anomalies_created.length : 0;
        const partialErrors = [
          ...(typeof ga4Info?.error === "string" ? [ga4Info.error] : []),
          ...(typeof gscInfo?.error === "string" ? [gscInfo.error] : []),
        ].filter(Boolean);
        onNotify(
          `${force ? "Force" : "Selected"} analytics sync finished (${anomalies} new anomaly bugs flagged)`
        );
        if (partialErrors.length > 0) {
          onNotify(partialErrors[0], "error");
        }
      }
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Analytics sync failed", "error");
    } finally {
      setSyncingMode(null);
    }
  };

  const handleEvaluateLift = async () => {
    setEvaluatingLift(true);
    try {
      const res = await api.evaluatePrLift();
      onNotify(
        `Evaluated PR Lift (GSC anchor ${res.max_gsc_date ?? "none"}): ${res.baselines_captured} baselines, ${res.d14_evaluated} +14d, ${res.d28_evaluated} +28d`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to evaluate PR lift", "error");
    } finally {
      setEvaluatingLift(false);
    }
  };

  const handleCreateBugForPage = async (page: SeoPageOpportunity) => {
    setCreatingBugUrl(page.page_url);
    try {
      const issues: string[] = [];
      if (page.has_index_issue) issues.push(`Index verdict: ${page.index_verdict}`);
      if (page.is_striking_distance) issues.push(`Striking distance pos ${page.gsc_position}`);
      if (page.is_low_ctr) issues.push(`Low CTR ${(page.gsc_ctr * 100).toFixed(2)}%`);
      const detailTag = issues.length > 0 ? issues.join(", ") : "SEO optimization opportunity";
      await api.createBug({
        title: `SEO task: ${page.page_url.replace(/^https?:\/\/[^/]+/, "") || "/"} (${detailTag})`,
        description: `Impressions: ${page.gsc_impressions}, Clicks: ${page.gsc_clicks}, CTR: ${(page.gsc_ctr * 100).toFixed(2)}%, Position: ${page.gsc_position ?? "-"}, Top query: ${page.top_query ?? "-"}, Coverage: ${page.coverage_state ?? "-"}`,
        severity: page.has_index_issue ? "high" : "medium",
        source: "manual",
        affected_url: page.page_url,
      });
      onNotify(`Created SEO bug/task for ${page.page_url}`);
      onNavigate("engineering");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to create bug task", "error");
    } finally {
      setCreatingBugUrl(null);
    }
  };

  const w7 = summary?.window_7d;
  const w28 = summary?.window_28d;
  const cat = summary?.catalog;
  const indexedRatio =
    cat && typeof cat.indexable_routes === "number" && typeof cat.total_routes === "number"
      ? `${cat.indexable_routes.toLocaleString()} / ${cat.total_routes.toLocaleString()}`
      : `${w7?.indexed_pages ?? summary?.inspected_passed_pages ?? 0}`;

  const effectiveSyncAcct = viewAccountId || actionAcctId;
  const analyticsSyncState = useMemo(() => {
    const analyticsRows = syncStates.filter((s) => s.resource_key.startsWith("analytics:"));
    if (effectiveSyncAcct > 0) {
      const exact =
        analyticsRows.find((s) => s.resource_key === `analytics:${effectiveSyncAcct}`) ??
        analyticsRows.find((s) => s.resource_key === `analytics:${effectiveSyncAcct}:all`) ??
        analyticsRows.find((s) => s.resource_key.startsWith(`analytics:${effectiveSyncAcct}:`));
      if (exact) return exact;
    }
    return analyticsRows[0] ?? null;
  }, [syncStates, effectiveSyncAcct]);

  const acctSelectorOptions = [
    {
      value: "0",
      label: `All Accounts Combined (${sources?.ops_accounts[0]?.label ? `sync uses ${sources.ops_accounts[0].label}` : "auto"})`,
    },
    ...(sources?.ops_accounts.map((a) => ({
      value: String(a.id),
      label: `${a.label} (${a.email_address})`,
    })) ?? []),
  ];

  const ga4SelectOptions = [
    { value: "", label: `-- All GA4 Properties (${ga4Options.length}) --` },
    ...ga4Options.map((o) => ({ value: o.id, label: o.label })),
  ];

  const gscSelectOptions = [
    { value: "", label: `-- All Search Console Sites (${gscOptions.length}) --` },
    ...gscOptions.map((o) => ({ value: o.url, label: o.label })),
  ];

  const effectiveAcctId = viewAccountId || actionAcctId;
  const activeAcct = sources?.ops_accounts.find((a) => a.id === effectiveAcctId);
  const missingAnyScope =
    activeAcct && (!activeAcct.has_analytics_scope || !activeAcct.has_webmasters_scope);

  const growthActions = (
    <HStack gap={2} align="center" wrap="wrap">
      <Button
        variant="secondary"
        size="sm"
        icon={<Settings2 className="w-3.5 h-3.5" />}
        label={showControls ? "Hide Property Filter" : "Filter Property"}
        onClick={() => setShowControls((v) => !v)}
      />
      <Selector
        label="Window"
        isLabelHidden
        size="sm"
        width={130}
        options={DAYS_OPTIONS}
        value={String(days)}
        onChange={(val) => setDays(Number(val))}
      />
      <Button
        variant="secondary"
        size="sm"
        isLoading={syncingMode === "all"}
        isDisabled={syncingMode !== null || !(viewAccountId || actionAcctId)}
        icon={<Database className="w-3.5 h-3.5" />}
        label={syncingMode === "all" ? "Loading Account..." : "Load All Data in Account"}
        onClick={() => void handleLoadAllInAccount(false)}
      />
      <Button
        variant="primary"
        size="sm"
        isLoading={syncingMode === "selected"}
        isDisabled={syncingMode !== null}
        icon={<RefreshCw className="w-3.5 h-3.5" />}
        label={syncingMode === "selected" ? "Syncing..." : "Sync Selected"}
        onClick={() => void handleSyncSelected(false)}
      />
      <Button
        variant="ghost"
        size="sm"
        label="Configure Bindings in Settings →"
        onClick={() => onNavigate("settings?tile=sync")}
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
                <Heading level={1}>GSC &amp; GA4 Traffic Intelligence</Heading>
                <Text type="supporting" color="secondary">
                  DB-first organic trend visualization, property auto-discovery, and striking-distance opportunities
                </Text>
              </VStack>
              {growthActions}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={5}>
            {embedded && <HStack justify="end">{growthActions}</HStack>}
            <HStack justify="between" align="center" gap={2} wrap="wrap">
              <SyncFreshnessBar
                state={analyticsSyncState}
                onForceSync={() => void handleSyncSelected(true)}
                syncing={syncingMode === "force"}
                forceLabel="Force Sync Now"
                disabled={syncingMode !== null}
              />
              <HStack gap={2} align="center" wrap="wrap">
                <Badge
                  variant={summary?.seo_intel.configured ? "success" : "neutral"}
                  label={
                    summary?.seo_intel.configured
                      ? `Keyword Planner: Active (${summary.seo_intel.used_today}/${summary.seo_intel.daily_limit})`
                      : "Keyword Planner: Optional (.env)"
                  }
                />
                {summary && (
                  <Badge
                    variant="neutral"
                    label={`URL Inspect PT: ${summary.gsc_inspect_quota.used}/${summary.gsc_inspect_quota.daily_limit}`}
                  />
                )}
              </HStack>
            </HStack>

            {showControls && (
              <Card padding={5} elevation="low">
                <VStack gap={4}>
                  <HStack justify="between" align="center" gap={3} wrap="wrap">
                    <VStack gap={0.5}>
                      <Heading level={3}>
                        Account, GA4 Property &amp; Search Console Site Selection
                      </Heading>
                      <Text type="supporting" color="secondary">
                        Load all properties in your Google account or manually select Account, GA4 ID, and GSC Site
                      </Text>
                    </VStack>
                    <HStack gap={2} align="center">
                      {(viewAccountId > 0 || viewGa4Id || viewGscUrl) && (
                        <Button
                          variant="secondary"
                          size="sm"
                          label="Show All Synced"
                          onClick={() => {
                            setViewAccountId(0);
                            setViewGa4Id("");
                            setViewGscUrl("");
                            setGa4Input("");
                            setGscInput("");
                          }}
                        />
                      )}
                      <Button
                        variant="secondary"
                        size="sm"
                        isLoading={discovering}
                        isDisabled={discovering || !(viewAccountId || actionAcctId)}
                        icon={<Search className="w-3.5 h-3.5" />}
                        label={discovering ? "Discovering..." : "Discover from Google"}
                        onClick={() => void handleDiscover(undefined, false, true)}
                      />
                    </HStack>
                  </HStack>

                  {sourcesError ? (
                    <Banner
                      status="error"
                      container="card"
                      title="Could not load workspace accounts"
                      description={`${sourcesError} — If you just updated OAS, restart oas dev so new routes load.`}
                      endContent={
                        <Button
                          variant="secondary"
                          size="sm"
                          label="Retry"
                          onClick={() => void load()}
                        />
                      }
                    />
                  ) : sources && sources.ops_accounts.length === 0 ? (
                    <Banner
                      status="warning"
                      container="card"
                      title="No active workspace_ops or both Google account found"
                      endContent={
                        <Button
                          variant="secondary"
                          size="sm"
                          label="Open Workspaces Settings"
                          onClick={() => onNavigate("settings?tile=workspaces")}
                        />
                      }
                    />
                  ) : missingAnyScope && activeAcct ? (
                    <Banner
                      status="warning"
                      container="card"
                      title={`Account ${activeAcct.label} requires additional Google scopes`}
                      description={`${!activeAcct.has_analytics_scope ? "analytics.readonly " : ""}${
                        !activeAcct.has_webmasters_scope ? "webmasters.readonly" : ""
                      }`}
                      endContent={
                        <Button
                          variant="secondary"
                          size="sm"
                          label="Upgrade Scopes in Settings"
                          onClick={() => onNavigate("settings?tile=workspaces")}
                        />
                      }
                    />
                  ) : null}

                  {sources && Object.keys(sources.discovery_errors).length > 0 && (
                    <Banner
                      status="warning"
                      container="card"
                      title="Discovery API Warnings"
                      description={Object.entries(sources.discovery_errors)
                        .map(([k, v]) => `${k.toUpperCase()}: ${v}`)
                        .join(" · ")}
                    />
                  )}

                  <form onSubmit={handleApplyManualDisplay}>
                    <VStack gap={3}>
                      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                        <Selector
                          label="Google Account (Display & Sync)"
                          options={acctSelectorOptions}
                          value={String(viewAccountId)}
                          onChange={(val) => handleAccountSelect(Number(val))}
                        />

                        <VStack gap={2}>
                          <Selector
                            label="GA4 Property ID (Display & Sync)"
                            options={ga4SelectOptions}
                            value={ga4Options.some((o) => o.id === viewGa4Id) ? viewGa4Id : ""}
                            onChange={(val) => {
                              setGa4Input(val);
                              setViewGa4Id(val);
                            }}
                          />
                          <TextInput
                            label="Manual GA4 Property ID"
                            isLabelHidden
                            size="sm"
                            placeholder="Manual GA4 Property ID (412345678)"
                            value={ga4Input}
                            onChange={(val) => setGa4Input(val)}
                          />
                        </VStack>

                        <VStack gap={2}>
                          <Selector
                            label="Search Console Site URL (Display & Sync)"
                            options={gscSelectOptions}
                            value={gscOptions.some((o) => o.url === viewGscUrl) ? viewGscUrl : ""}
                            onChange={(val) => {
                              setGscInput(val);
                              setViewGscUrl(val);
                            }}
                          />
                          <TextInput
                            label="Manual GSC URL"
                            isLabelHidden
                            size="sm"
                            placeholder="Manual GSC URL (sc-domain:...)"
                            value={gscInput}
                            onChange={(val) => setGscInput(val)}
                          />
                        </VStack>
                      </div>

                      <HStack justify="between" align="center" wrap="wrap" gap={2}>
                        <Text type="supporting" color="secondary">
                          Viewing:{" "}
                          <Text type="code">
                            {viewAccountId ? `account #${viewAccountId}` : "All Accounts"}
                          </Text>{" "}
                          · GA4: <Text type="code">{viewGa4Id || "All"}</Text> · GSC:{" "}
                          <Text type="code">{viewGscUrl || "All"}</Text>
                        </Text>
                        <HStack gap={2}>
                          <Button type="submit" variant="secondary" size="sm" label="Apply Filter" />
                          <Button
                            variant="ghost"
                            size="sm"
                            label="Edit Bindings in Settings →"
                            onClick={() => onNavigate("settings?tile=sync")}
                          />
                        </HStack>
                      </HStack>
                    </VStack>
                  </form>
                </VStack>
              </Card>
            )}

            {/* KPI Strip */}
            <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3.5">
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    GSC Clicks (7d / 28d)
                  </Text>
                  <Text type="large" weight="bold" hasTabularNumbers>
                    {w7?.gsc_clicks ?? 0} / {w28?.gsc_clicks ?? 0}
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Impressions (7d / 28d)
                  </Text>
                  <Text type="large" weight="bold" hasTabularNumbers>
                    {(w7?.gsc_impressions ?? 0).toLocaleString()} /{" "}
                    {(w28?.gsc_impressions ?? 0).toLocaleString()}
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Avg Position (7d)
                  </Text>
                  <Text type="large" weight="bold" hasTabularNumbers>
                    {w7?.gsc_avg_position ?? "-"}
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    GA4 Engaged (7d / 28d)
                  </Text>
                  <Text type="large" weight="bold" hasTabularNumbers>
                    {w7?.ga4_engaged_sessions ?? 0} / {w28?.ga4_engaged_sessions ?? 0}
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Indexed / Catalog Pages
                  </Text>
                  <Text type="large" weight="bold" hasTabularNumbers>
                    {indexedRatio}
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    GSC Lag Anchor
                  </Text>
                  <Text type="code">{w7?.gsc_max_date ?? "Not synced"}</Text>
                </VStack>
              </Card>
            </div>

            <Card padding={5} elevation="low">
              <VStack gap={3}>
                <HStack justify="between" align="center">
                  <VStack gap={0.5}>
                    <Heading level={3}>Organic Traffic Trend (GSC Clicks vs GA4 Sessions)</Heading>
                    <Text type="supporting" color="secondary">
                      Anchored cleanly to available daily data across GSC (2–3d lag) and GA4
                    </Text>
                  </VStack>
                  <TrendingUp className="w-4 h-4" />
                </HStack>
                <Divider />
                <TrendChart series={summary?.series ?? []} />
              </VStack>
            </Card>

            <Card padding={5} elevation="low">
              <VStack gap={4}>
                <HStack justify="between" align="center" wrap="wrap" gap={3}>
                  <VStack gap={0.5}>
                    <Heading level={3}>Page Opportunities &amp; Indexation Intelligence</Heading>
                    <Text type="supporting" color="secondary">
                      Filter striking-distance pages (pos 4–18), low CTR (&lt;2.5%), or URL Inspection issues
                    </Text>
                  </VStack>
                  <TabList
                    value={filter}
                    onChange={(v) => setFilter(v as PageFilter)}
                    size="sm"
                  >
                    <Tab value="all" label="All Pages" />
                    <Tab value="striking_distance" label="Striking Distance" />
                    <Tab value="low_ctr" label="Low CTR (<2.5%)" />
                    <Tab value="index_issues" label="Index Issues" />
                  </TabList>
                </HStack>

                <div style={{ overflowX: "auto" }}>
                  <Table density="compact" dividers="rows" hasHover>
                    <TableHeader>
                      <TableRow isHeaderRow>
                        <TableHeaderCell>Page URL &amp; Top Query</TableHeaderCell>
                        <TableHeaderCell>Clicks</TableHeaderCell>
                        <TableHeaderCell>Impr</TableHeaderCell>
                        <TableHeaderCell>CTR</TableHeaderCell>
                        <TableHeaderCell>Pos</TableHeaderCell>
                        <TableHeaderCell>GA4 Sess</TableHeaderCell>
                        <TableHeaderCell>Index Verdict</TableHeaderCell>
                        <TableHeaderCell>Action</TableHeaderCell>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {pages.map((p) => (
                        <TableRow key={p.page_url}>
                          <TableCell>
                            <VStack gap={0} maxWidth={300}>
                              <Text type="code" maxLines={1}>
                                {p.page_url}
                              </Text>
                              {p.top_query && (
                                <Text type="supporting" color="secondary" maxLines={1}>
                                  query: {p.top_query}
                                </Text>
                              )}
                            </VStack>
                          </TableCell>
                          <TableCell>
                            <Text type="code" hasTabularNumbers>
                              {p.gsc_clicks}
                            </Text>
                          </TableCell>
                          <TableCell>
                            <Text type="code" hasTabularNumbers>
                              {p.gsc_impressions}
                            </Text>
                          </TableCell>
                          <TableCell>
                            <Text type="code" hasTabularNumbers>
                              {(p.gsc_ctr * 100).toFixed(2)}%
                            </Text>
                          </TableCell>
                          <TableCell>
                            <Text type="code" hasTabularNumbers>
                              {p.gsc_position !== null ? p.gsc_position.toFixed(1) : "-"}
                            </Text>
                          </TableCell>
                          <TableCell>
                            <Text type="code" hasTabularNumbers>
                              {p.ga4_sessions}
                            </Text>
                          </TableCell>
                          <TableCell>
                            {p.index_verdict ? (
                              <StatusBadge value={p.index_verdict} />
                            ) : (
                              <Text type="supporting" color="secondary">
                                -
                              </Text>
                            )}
                          </TableCell>
                          <TableCell>
                            <HStack justify="end" gap={1.5} wrap="nowrap">
                              {onOpenSeoAudit && (
                                <Button
                                  variant="secondary"
                                  size="sm"
                                  icon={<Sparkles className="w-3 h-3" />}
                                  label="Audit in Studio"
                                  onClick={() => {
                                    onOpenSeoAudit(p.page_url);
                                    onNavigate("seo_studio");
                                  }}
                                />
                              )}
                              <Button
                                variant="secondary"
                                size="sm"
                                isLoading={creatingBugUrl === p.page_url}
                                isDisabled={creatingBugUrl === p.page_url}
                                icon={<Bug className="w-3 h-3" />}
                                label="Create Bug"
                                onClick={() => void handleCreateBugForPage(p)}
                              />
                            </HStack>
                          </TableCell>
                        </TableRow>
                      ))}
                      {pages.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={8}>
                            <EmptyState
                              title={`No matching pages found for filter "${filter}"`}
                              isCompact
                            />
                          </TableCell>
                        </TableRow>
                      )}
                    </TableBody>
                  </Table>
                </div>
              </VStack>
            </Card>
            <Card padding={5} elevation="low">
              <VStack gap={4}>
                <HStack justify="between" align="center" wrap="wrap" gap={3}>
                  <VStack gap={0.5}>
                    <Heading level={3}>Post-Merge SEO Lift (+14d / +28d)</Heading>
                    <Text type="supporting" color="secondary">
                      Closed-loop GSC merge baselines and +14d / +28d CTR &amp; click deltas for SEO PRs
                    </Text>
                  </VStack>
                  <HStack gap={2} align="center" wrap="wrap">
                    <TabList
                      value={liftStatusFilter}
                      onChange={(v) => setLiftStatusFilter(v)}
                      size="sm"
                    >
                      <Tab value="all" label="All" />
                      <Tab value="pending_merge" label="Pending Merge" />
                      <Tab value="baseline_captured" label="Baseline Captured" />
                      <Tab value="d14_evaluated" label="+14d" />
                      <Tab value="completed" label="Completed" />
                    </TabList>
                    <Button
                      variant="secondary"
                      size="sm"
                      isLoading={evaluatingLift}
                      isDisabled={evaluatingLift}
                      icon={<RefreshCw className="w-3.5 h-3.5" />}
                      label="Evaluate Lift"
                      onClick={() => void handleEvaluateLift()}
                    />
                  </HStack>
                </HStack>

                <div style={{ overflowX: "auto" }}>
                  <Table density="compact" dividers="rows" hasHover>
                    <TableHeader>
                      <TableRow isHeaderRow>
                        <TableHeaderCell>Page &amp; PR</TableHeaderCell>
                        <TableHeaderCell>Status</TableHeaderCell>
                        <TableHeaderCell>Merged</TableHeaderCell>
                        <TableHeaderCell>Baseline (7d)</TableHeaderCell>
                        <TableHeaderCell>+14d Lift</TableHeaderCell>
                        <TableHeaderCell>+28d Lift</TableHeaderCell>
                        <TableHeaderCell>Links</TableHeaderCell>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {liftItems.map((item) => (
                        <TableRow key={item.id}>
                          <TableCell>
                            <VStack gap={0.5} maxWidth={280}>
                              <Text type="code" maxLines={1}>{item.page_url}</Text>
                              <Text type="supporting" color="secondary" maxLines={1}>
                                PR #{item.pr_number ?? item.codebase_pr_id} · {item.opportunity_type}
                              </Text>
                            </VStack>
                          </TableCell>
                          <TableCell>
                            <StatusBadge value={item.status} />
                          </TableCell>
                          <TableCell>
                            <Text type="supporting" color="secondary" hasTabularNumbers>
                              {formatTime(item.merged_at)}
                            </Text>
                          </TableCell>
                          <TableCell>
                            {item.baseline_clicks != null ? (
                              <Text type="code" hasTabularNumbers>
                                {item.baseline_clicks} clk · {((item.baseline_ctr ?? 0) * 100).toFixed(2)}% · pos{" "}
                                {item.baseline_position?.toFixed(1) ?? "-"}
                              </Text>
                            ) : (
                              <Text type="supporting" color="secondary">-</Text>
                            )}
                          </TableCell>
                          <TableCell>
                            {item.d14_click_delta != null ? (
                              <HStack gap={1} wrap="wrap">
                                <Badge
                                  variant={item.d14_click_delta >= 0 ? "success" : "error"}
                                  label={`${item.d14_click_delta >= 0 ? "+" : ""}${item.d14_click_delta} clk`}
                                />
                                <Badge
                                  variant={(item.d14_ctr_delta ?? 0) >= 0 ? "success" : "warning"}
                                  label={`${(item.d14_ctr_delta ?? 0) >= 0 ? "+" : ""}${((item.d14_ctr_delta ?? 0) * 100).toFixed(2)}pp`}
                                />
                              </HStack>
                            ) : (
                              <Text type="supporting" color="secondary">-</Text>
                            )}
                          </TableCell>
                          <TableCell>
                            {item.d28_click_delta != null ? (
                              <HStack gap={1} wrap="wrap">
                                <Badge
                                  variant={item.d28_click_delta >= 0 ? "success" : "error"}
                                  label={`${item.d28_click_delta >= 0 ? "+" : ""}${item.d28_click_delta} clk`}
                                />
                                <Badge
                                  variant={(item.d28_ctr_delta ?? 0) >= 0 ? "success" : "warning"}
                                  label={`${(item.d28_ctr_delta ?? 0) >= 0 ? "+" : ""}${((item.d28_ctr_delta ?? 0) * 100).toFixed(2)}pp`}
                                />
                              </HStack>
                            ) : (
                              <Text type="supporting" color="secondary">-</Text>
                            )}
                          </TableCell>
                          <TableCell>
                            <HStack gap={1.5} wrap="wrap">
                              {item.pr_url && (
                                <Link href={item.pr_url} isExternalLink>PR</Link>
                              )}
                              {item.goal_id && (
                                <Badge variant="info" label={`Goal #${item.goal_id}`} />
                              )}
                              {item.seo_audit_id && (
                                <Badge variant="neutral" label={`Audit #${item.seo_audit_id}`} />
                              )}
                            </HStack>
                          </TableCell>
                        </TableRow>
                      ))}
                      {liftItems.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={7}>
                            <EmptyState
                              title="No SEO PR lift tracking rows yet"
                              description="Open a live Fix PR from SEO Audit Studio to start closed-loop baseline and +14d/+28d lift tracking."
                              isCompact
                            />
                          </TableCell>
                        </TableRow>
                      )}
                    </TableBody>
                  </Table>
                </div>
              </VStack>
            </Card>
          </VStack>
        </LayoutContent>
      }
    />
  );
}
