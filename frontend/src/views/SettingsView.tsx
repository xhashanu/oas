import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Bot,
  Globe,
  Monitor,
  Palette,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Wifi,
} from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { BreadcrumbItem, Breadcrumbs } from "@astryxdesign/core/Breadcrumbs";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { ClickableCard } from "@astryxdesign/core/ClickableCard";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { Slider } from "@astryxdesign/core/Slider";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Switch } from "@astryxdesign/core/Switch";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  AuditItem,
  BacklinkStatsResponse,
  BrandKit,
  BrowserProxyConfig,
  BrowserProxyTestResult,
  OverviewResponse,
  RuntimeConfig,
  SearchStatusResponse,
  SyncStatusResponse,
  VerifierStatusResponse,
  WorkspaceAccount,
} from "../api/client";
import { BrandKitTile } from "../components/settings/BrandKitTile";
import { SyncBindingsTile } from "../components/settings/SyncBindingsTile";
import { SystemAuditTile } from "../components/settings/SystemAuditTile";
import { LoadingState } from "../components/ui";
import { QueriesSuppressionView } from "./QueriesSuppressionView";
import { WorkspacesView } from "./WorkspacesView";

export type SettingsTileId =
  | "autonomy"
  | "workspaces"
  | "deliverability"
  | "browser"
  | "discovery"
  | "brand-kit"
  | "sync"
  | "system";

const AUTONOMY_OPTIONS = [
  { value: "tier1", label: "tier1 (Supervised — All drafts & actions require human approval)" },
  { value: "tier2", label: "tier2 (Balanced Auto — Policy-gated follow-ups & safe PRs)" },
  { value: "tier3", label: "tier3 (Full Guardrail Auto)" },
];

const VARIANT_OPTIONS = [
  { value: "default", label: "default (Direct Broken-Link)" },
  { value: "value_first", label: "value_first (Value-First)" },
  { value: "concise_nudge", label: "concise_nudge (Concise Nudge)" },
  { value: "auto", label: "auto (Balanced A/B Rotation)" },
];

const BROWSER_LLM_OPTIONS = [
  { value: "gemini", label: "gemini (ChatGoogle · gemini-2.5-flash)" },
  { value: "openai", label: "openai (ChatOpenAI)" },
  { value: "anthropic", label: "anthropic (ChatAnthropic)" },
  { value: "ollama", label: "ollama (Local Free LLM)" },
  { value: "browser_use", label: "browser_use (ChatBrowserUse Cloud)" },
];

const BROWSER_MODE_OPTIONS = [
  { value: "agent", label: "agent (Strict .env LLM browser-use Agent)" },
];

const PROXY_PROTOCOL_OPTIONS = [
  { value: "http", label: "HTTP (CONNECT + Plain)" },
  { value: "https", label: "HTTPS (TLS Upstream)" },
  { value: "socks5", label: "SOCKS5 (Remote DNS)" },
  { value: "socks5h", label: "SOCKS5h (Remote DNS / Mobile Tunnel)" },
];

interface TileDef {
  id: SettingsTileId;
  title: string;
  description: string;
  summary: string;
  keywords: string[];
  icon: React.ComponentType<React.SVGProps<SVGSVGElement>>;
}

export function SettingsView({
  initialTile = null,
  onClearInitialTile,
  overview,
  verifierStatus,
  onRefreshOverview,
  onNavigate,
  onNotify,
}: {
  initialTile?: SettingsTileId | null;
  onClearInitialTile?: () => void;
  overview?: OverviewResponse | null;
  verifierStatus?: VerifierStatusResponse | null;
  onRefreshOverview?: () => void;
  onNavigate?: (tab: string) => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [selectedTile, setSelectedTile] = useState<SettingsTileId | null>(initialTile);
  const [tileSearch, setTileSearch] = useState("");

  const [cfg, setCfg] = useState<RuntimeConfig | null>(null);
  const [audit, setAudit] = useState<AuditItem[]>([]);
  const [workspaces, setWorkspaces] = useState<WorkspaceAccount[]>([]);
  const [browserQuota, setBrowserQuota] = useState<BacklinkStatsResponse["browser_quota"] | null>(
    null
  );
  const [syncStatus, setSyncStatus] = useState<SyncStatusResponse | null>(null);
  const [brandKit, setBrandKit] = useState<BrandKit | null>(null);
  const [searchStatus, setSearchStatus] = useState<SearchStatusResponse | null>(null);
  const [suppressionCount, setSuppressionCount] = useState(0);
  const [queryCount, setQueryCount] = useState(0);

  const [saving, setSaving] = useState(false);
  const [togglingOutbound, setTogglingOutbound] = useState(false);

  // Browser Proxy state
  const [proxyCfg, setProxyCfg] = useState<BrowserProxyConfig | null>(null);
  const [proxyUsername, setProxyUsername] = useState("");
  const [proxyPassword, setProxyPassword] = useState("");
  const [proxyClearCreds, setProxyClearCreds] = useState(false);
  const [proxyBypassInput, setProxyBypassInput] = useState("");
  const [proxyTesting, setProxyTesting] = useState(false);
  const [proxySaving, setProxySaving] = useState(false);
  const [proxyTestResult, setProxyTestResult] = useState<BrowserProxyTestResult | null>(null);

  useEffect(() => {
    if (initialTile) {
      setSelectedTile(initialTile);
      onClearInitialTile?.();
    }
  }, [initialTile, onClearInitialTile]);

  const load = useCallback(async () => {
    try {
      const [cRes, aRes, wRes, bRes, pRes, sRes, bkRes, supRes, qRes, stRes] =
        await Promise.all([
          api.getConfig(),
          api.listAudit(),
          api.listWorkspaces().catch(() => ({ workspaces: [] as WorkspaceAccount[] })),
          api.getBacklinksStats().catch(() => null),
          api.getBrowserProxy().catch(() => null),
          api.getSyncStatus().catch(() => null),
          api.getBrandKit().catch(() => null),
          api.listSuppression().catch(() => ({ entries: [] })),
          api.listQueries().catch(() => ({ queries: [] })),
          api.getSearchStatus().catch(() => null),
        ]);
      setCfg(cRes);
      setAudit(aRes.items);
      setWorkspaces(wRes.workspaces ?? []);
      setBrowserQuota(bRes?.browser_quota ?? null);
      setSyncStatus(sRes);
      setBrandKit(bkRes);
      setSuppressionCount(supRes.entries.length);
      setQueryCount(qRes.queries.length);
      setSearchStatus(stRes);
      if (pRes) {
        setProxyCfg(pRes);
        setProxyBypassInput((pRes.bypass_hosts ?? []).join(", "));
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load settings", "error");
    }
  }, [onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

  const reloadAudit = useCallback(async (actorScope?: string) => {
    try {
      const aRes = await api.listAudit(actorScope);
      setAudit(aRes.items);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to reload audit log", "error");
    }
  }, [onNotify]);

  const selectTile = (tile: SettingsTileId | null) => {
    setSelectedTile(tile);
    onNavigate?.(tile ? `settings?tile=${tile}` : "settings");
  };

  const handleToggleOutbound = async (paused: boolean) => {
    setTogglingOutbound(true);
    try {
      if (paused) {
        await api.pauseOutbound("Paused from Settings -> Autonomy & Kill-Switch");
        onNotify("Outbound sending paused");
      } else {
        await api.resumeOutbound();
        onNotify("Outbound sending resumed");
      }
      await load();
      onRefreshOverview?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to toggle outbound", "error");
    } finally {
      setTogglingOutbound(false);
    }
  };

  const handleSaveRuntimeConfig = async () => {
    if (!cfg) return;
    setSaving(true);
    try {
      const updated = await api.updateConfig({
        autonomy_tier: cfg.autonomy_tier,
        daily_draft_cap: cfg.daily_draft_cap,
        max_pages_per_pr: cfg.max_pages_per_pr,
        domain_cooldown_days: cfg.domain_cooldown_days,
        max_contacts_per_domain: cfg.max_contacts_per_domain,
        bounce_rate_breaker_pct: cfg.bounce_rate_breaker_pct,
        min_send_gap_seconds: cfg.min_send_gap_seconds,
        max_send_gap_seconds: cfg.max_send_gap_seconds,
        followup_wait_days: cfg.followup_wait_days,
        require_verified_to_send: cfg.require_verified_to_send ?? true,
        allow_risky_catchall: cfg.allow_risky_catchall ?? false,
        allow_high_confidence_mailto_guess: cfg.allow_high_confidence_mailto_guess ?? false,
        min_guess_deliverability_score: cfg.min_guess_deliverability_score ?? 0.75,
        allow_pattern_guess_send: cfg.allow_pattern_guess_send ?? false,
        default_template_variant: cfg.default_template_variant ?? "default",
        quiet_hours_enabled: cfg.quiet_hours_enabled ?? false,
        quiet_hours_start_hour: cfg.quiet_hours_start_hour ?? 22,
        quiet_hours_end_hour: cfg.quiet_hours_end_hour ?? 7,
        auto_approve_verified_followups: cfg.auto_approve_verified_followups ?? false,
        auto_approve_root_seo_prs: cfg.auto_approve_root_seo_prs ?? false,
        browser_use_enabled: cfg.browser_use_enabled ?? true,
        browser_use_unlimited: cfg.browser_use_unlimited ?? false,
        browser_use_mode: "agent",
        browser_use_llm_provider: cfg.browser_use_llm_provider ?? "gemini",
        browser_use_llm_model: cfg.browser_use_llm_model ?? "gemini-2.5-flash",
        browser_use_headless: cfg.browser_use_headless ?? true,
        browser_use_vision_enabled: cfg.browser_use_vision_enabled ?? true,
        browser_use_otp_enabled: cfg.browser_use_otp_enabled ?? true,
        browser_use_otp_account_label: cfg.browser_use_otp_account_label ?? null,
        browser_use_allow_password_signup: cfg.browser_use_allow_password_signup ?? false,
        browser_use_non_captcha_max_retries: cfg.browser_use_non_captcha_max_retries ?? 2,
        browser_use_session_ttl_hours: cfg.browser_use_session_ttl_hours ?? 72,
        browser_use_daily_limit: cfg.browser_use_daily_limit ?? 15,
        brand_profile_daily_limit: cfg.brand_profile_daily_limit ?? 15,
        directory_daily_limit: cfg.directory_daily_limit ?? 8,
        contact_form_daily_limit: cfg.contact_form_daily_limit ?? 10,
        github_pr_daily_limit: cfg.github_pr_daily_limit ?? 3,
        listicle_daily_limit: cfg.listicle_daily_limit ?? 10,
        auto_execute_awesome_draft_prs: cfg.auto_execute_awesome_draft_prs ?? false,
        auto_execute_canonical_syndication_drafts:
          cfg.auto_execute_canonical_syndication_drafts ?? false,
        funnel_auto_discover_enabled: cfg.funnel_auto_discover_enabled ?? true,
        funnel_auto_preview_enabled: cfg.funnel_auto_preview_enabled ?? true,
        funnel_auto_execute_approved: cfg.funnel_auto_execute_approved ?? true,
        funnel_auto_approve_safe_directories: cfg.funnel_auto_approve_safe_directories ?? false,
      });
      setCfg(updated);
      onNotify(`Saved RuntimeConfig v${updated.version}`);
      await load();
      onRefreshOverview?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Save failed", "error");
    } finally {
      setSaving(false);
    }
  };

  const handleTestProxy = async () => {
    if (!proxyCfg) return;
    setProxyTesting(true);
    try {
      const res = await api.testBrowserProxy({
        enabled: proxyCfg.enabled,
        fail_closed: proxyCfg.fail_closed,
        label: proxyCfg.label,
        protocol: proxyCfg.protocol,
        host: proxyCfg.host,
        port: proxyCfg.port,
        username: proxyUsername.trim() || undefined,
        password: proxyPassword || undefined,
        clear_credentials: proxyClearCreds,
      });
      setProxyTestResult(res);
      if (res.ok) {
        onNotify(`Proxy verified · Exit IP: ${res.exit_ip ?? "?"} (${res.latency_ms}ms)`);
      } else {
        onNotify(res.error || "Proxy connection test failed", "error");
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Proxy test failed", "error");
    } finally {
      setProxyTesting(false);
    }
  };

  const handleSaveProxy = async () => {
    if (!proxyCfg) return;
    setProxySaving(true);
    try {
      const bypassHosts = proxyBypassInput
        .split(/[,\n]/)
        .map((h) => h.trim())
        .filter(Boolean);
      const updated = await api.updateBrowserProxy({
        enabled: proxyCfg.enabled,
        fail_closed: proxyCfg.fail_closed,
        label: proxyCfg.label,
        protocol: proxyCfg.protocol,
        host: proxyCfg.host,
        port: proxyCfg.port,
        username: proxyUsername.trim() || undefined,
        password: proxyPassword || undefined,
        clear_credentials: proxyClearCreds,
        bypass_hosts: bypassHosts,
      });
      setProxyCfg(updated);
      setProxyUsername("");
      setProxyPassword("");
      setProxyClearCreds(false);
      onNotify(
        updated.enabled
          ? `Saved & applied proxy '${updated.label}' (${updated.protocol}://${updated.host}:${updated.port})`
          : "Saved & switched browser to Direct IP"
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save browser proxy", "error");
    } finally {
      setProxySaving(false);
    }
  };

  const tiles = useMemo<TileDef[]>(() => {
    const outboundPaused = Boolean(overview?.controls.outbound_paused);
    const activeWs = workspaces.filter((w) => w.status === "active").length;
    const bouncePct = ((overview?.current.bounce_rate ?? 0) * 100).toFixed(1);
    const browserUsed = browserQuota?.used ?? 0;
    const browserLimit = browserQuota?.daily_limit ?? cfg?.browser_use_daily_limit ?? 15;
    const cseUsed = searchStatus?.google_cse.used ?? 0;
    const cseLimit = searchStatus?.google_cse.daily_limit ?? 100;
    const workers = Number(overview?.components.active_workers ?? 0);
    const dbOk = overview?.components.primary_db === "ok";

    return [
      {
        id: "autonomy",
        title: "Autonomy & Kill-Switch",
        description: "Outbound master kill-switch, autonomy tier (Tier 1/2/3), opt-in auto-approvals, and quiet hours",
        summary: `${cfg?.autonomy_tier ?? "tier1"} · ${outboundPaused ? "Paused" : "Outbound Active"}`,
        keywords: ["autonomy", "tier", "kill", "pause", "outbound", "quiet hours", "auto-approve"],
        icon: ShieldAlert,
      },
      {
        id: "workspaces",
        title: "Workspaces & OAuth",
        description: "Connect Google Workspace mailboxes, upgrade OAuth scopes, run token sweeps, and select OTP mailbox",
        summary: `${activeWs} Active · ${workspaces.length} Total`,
        keywords: ["workspace", "oauth", "gmail", "google", "token", "otp", "mailbox", "scopes"],
        icon: Globe,
      },
      {
        id: "deliverability",
        title: "Deliverability & Suppression",
        description: "Warmup & cooldown caps, Sellbird verifier rules, verifier provider status, and suppression blocklist",
        summary: `Bounce ${bouncePct}% · ${suppressionCount} Suppressed`,
        keywords: ["sellbird", "deliverability", "bounce", "warmup", "suppression", "blocklist", "catch-all"],
        icon: ShieldCheck,
      },
      {
        id: "browser",
        title: "Browser Agent, Funnels & Proxy",
        description: "Browser-use LLM vision settings, OTP & password-signup toggles, funnel caps, and residential proxy",
        summary: `${cfg?.browser_use_llm_provider ?? "gemini"} · ${browserUsed}/${browserLimit}${
          proxyCfg?.enabled ? " · Proxy On" : ""
        }`,
        keywords: ["browser", "vision", "llm", "proxy", "socks5", "residential", "funnel", "cap", "ttl"],
        icon: Monitor,
      },
      {
        id: "discovery",
        title: "Discovery & Queries",
        description: "Google CSE quota, live test search, Discovery Query Queue CRUD, brand excludes & robots.txt delay",
        summary: `CSE ${cseUsed}/${cseLimit} · ${queryCount} Queries`,
        keywords: ["cse", "search", "query", "discovery", "robots", "politeness", "exclude"],
        icon: Search,
      },
      {
        id: "brand-kit",
        title: "Brand Kit & Site Profile",
        description: "Taglines, 150w & 300w directory copy, social handles, logo/screenshot assets, and site repo profile",
        summary: `${brandKit?.site_name || syncStatus?.site_profile?.site_name || "Site"} · ${
          brandKit?.logo_asset ? "Logo Ready" : "No Logo"
        }`,
        keywords: ["brand", "kit", "logo", "screenshot", "tagline", "repo", "site profile", "migrations"],
        icon: Palette,
      },
      {
        id: "sync",
        title: "Analytics, Calendar & Sheets",
        description: "GA4/GSC multi-property bindings, Calendar & Master Sheet bindings, SyncGuard 24h & PSI/DataForSEO",
        summary: `${syncStatus?.total_calls_saved ?? 0} Calls Saved`,
        keywords: ["ga4", "gsc", "analytics", "calendar", "sheet", "syncguard", "reconcile", "pagespeed", "dataforseo"],
        icon: RefreshCw,
      },
      {
        id: "system",
        title: "System, Jobs & Audit",
        description: "Background job queue monitor, security audit_log explorer, readiness probes, and key rotation guide",
        summary: `Workers: ${workers} · ${dbOk ? "Ready" : "Check"}`,
        keywords: ["jobs", "workers", "audit", "readiness", "lychee", "playwright", "redis", "keys", "rotation"],
        icon: Bot,
      },
    ];
  }, [cfg, overview, workspaces, browserQuota, searchStatus, suppressionCount, queryCount, brandKit, syncStatus, proxyCfg]);

  const filteredTiles = useMemo(() => {
    const q = tileSearch.trim().toLowerCase();
    if (!q) return tiles;
    return tiles.filter(
      (t) =>
        t.title.toLowerCase().includes(q) ||
        t.description.toLowerCase().includes(q) ||
        t.summary.toLowerCase().includes(q) ||
        t.keywords.some((k) => k.includes(q))
    );
  }, [tiles, tileSearch]);

  const activeTileMeta = tiles.find((t) => t.id === selectedTile) ?? null;

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        <LayoutHeader hasDivider>
          <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
            <VStack gap={1}>
              {activeTileMeta ? (
                <Breadcrumbs>
                  <BreadcrumbItem onClick={() => selectTile(null)}>Settings</BreadcrumbItem>
                  <BreadcrumbItem isCurrent>{activeTileMeta.title}</BreadcrumbItem>
                </Breadcrumbs>
              ) : null}
              <Heading level={1}>{activeTileMeta ? activeTileMeta.title : "Settings"}</Heading>
              <Text type="supporting" color="secondary">
                {activeTileMeta
                  ? activeTileMeta.description
                  : "Unified 8-Tile Control Center — every key, kill-switch, cap, brand asset, and sync binding lives here"}
              </Text>
            </VStack>
            <HStack gap={2} align="center">
              {activeTileMeta && (
                <Button
                  variant="secondary"
                  size="sm"
                  label="← All 8 Settings Tiles"
                  onClick={() => selectTile(null)}
                />
              )}
              <Button
                variant="ghost"
                size="sm"
                isIconOnly
                label="Refresh settings"
                icon={<Icon icon={RefreshCw} size="xsm" />}
                onClick={() => void load()}
              />
            </HStack>
          </HStack>
        </LayoutHeader>
      }
      content={
        <LayoutContent padding={0}>
          {!activeTileMeta ? (
            <VStack gap={5}>
              <Card padding={4} elevation="low">
                <TextInput
                  label="Filter Settings"
                  isLabelHidden
                  value={tileSearch}
                  onChange={setTileSearch}
                  placeholder="Search settings (e.g. proxy, sellbird, suppression, brand kit, gsc, audit, autonomy)..."
                  startIcon={<Icon icon={Search} size="xsm" />}
                  hasClear
                />
              </Card>

              {filteredTiles.length === 0 ? (
                <EmptyState
                  title="No matching settings tile"
                  description="Try clearing your search filter to inspect all 8 tiles."
                  actions={
                    <Button variant="secondary" size="sm" label="Clear Search" onClick={() => setTileSearch("")} />
                  }
                />
              ) : (
                <Grid columns={{ minWidth: 270, max: 4 }} gap={4}>
                  {filteredTiles.map((tile) => (
                    <ClickableCard
                      key={tile.id}
                      label={tile.title}
                      padding={5}
                      elevation="low"
                      onClick={() => selectTile(tile.id)}
                    >
                      <VStack gap={3}>
                        <HStack justify="between" align="center" gap={2}>
                          <Icon icon={tile.icon} size="md" color="accent" />
                          <Badge variant="info" label={tile.summary} />
                        </HStack>
                        <VStack gap={1}>
                          <Heading level={4}>{tile.title}</Heading>
                          <Text type="supporting" color="secondary">
                            {tile.description}
                          </Text>
                        </VStack>
                        <Text type="label" color="accent">
                          Open Controls →
                        </Text>
                      </VStack>
                    </ClickableCard>
                  ))}
                </Grid>
              )}
            </VStack>
          ) : (
            <VStack gap={5}>
              {/* TILE 1: Autonomy & Kill-Switch */}
              {selectedTile === "autonomy" && (
                <>
                  <Card padding={5} elevation="low">
                    <VStack gap={3}>
                      <HStack justify="between" align="center" gap={3} wrap="wrap">
                        <VStack gap={0.5}>
                          <Heading level={3}>Master Outbound Kill-Switch</Heading>
                          <Text type="supporting" color="secondary">
                            Immediately halt or resume all automated Gmail sending and outreach workers
                          </Text>
                        </VStack>
                        <Button
                          variant={overview?.controls.outbound_paused ? "primary" : "destructive"}
                          size="sm"
                          isLoading={togglingOutbound}
                          label={
                            overview?.controls.outbound_paused
                              ? "Resume Outbound Sending"
                              : "Emergency Pause Outbound"
                          }
                          onClick={() =>
                            void handleToggleOutbound(!overview?.controls.outbound_paused)
                          }
                        />
                      </HStack>
                      {overview?.controls.outbound_paused && (
                        <Banner
                          status="error"
                          title="Outbound Currently Paused"
                          description={overview.controls.pause_reason || "Stopped by owner"}
                        />
                      )}
                    </VStack>
                  </Card>

                  <Card padding={5} elevation="low">
                    {!cfg ? (
                      <LoadingState text="Loading autonomy configuration..." />
                    ) : (
                      <VStack gap={4}>
                        <HStack justify="between" align="center" wrap="wrap" gap={2}>
                          <Heading level={3}>Autonomy Tier, Opt-Ins &amp; Quiet Hours</Heading>
                          <Button
                            variant="primary"
                            size="sm"
                            isLoading={saving}
                            label={saving ? "Saving..." : "Save Autonomy Config"}
                            onClick={() => void handleSaveRuntimeConfig()}
                          />
                        </HStack>
                        <Divider />
                        <FormLayout>
                          <Selector
                            label="Autonomy Tier"
                            options={AUTONOMY_OPTIONS}
                            value={cfg.autonomy_tier}
                            onChange={(val) =>
                              setCfg({
                                ...cfg,
                                autonomy_tier: val as RuntimeConfig["autonomy_tier"],
                              })
                            }
                          />
                          <Grid columns={{ minWidth: 200, max: 3 }} gap={3}>
                            <NumberInput
                              label="Daily Draft Cap"
                              min={1}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.daily_draft_cap}
                              onChange={(val) => setCfg({ ...cfg, daily_draft_cap: val })}
                            />
                            <NumberInput
                              label="Max Pages / PR"
                              min={1}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.max_pages_per_pr}
                              onChange={(val) => setCfg({ ...cfg, max_pages_per_pr: val })}
                            />
                            <Selector
                              label="Default Template Variant"
                              options={VARIANT_OPTIONS}
                              value={cfg.default_template_variant ?? "default"}
                              onChange={(val) =>
                                setCfg({
                                  ...cfg,
                                  default_template_variant:
                                    val as RuntimeConfig["default_template_variant"],
                                })
                              }
                            />
                          </Grid>

                          <Divider />
                          <Heading level={4}>Tier 2 / Tier 3 Policy-Gated Toggles</Heading>
                          {cfg.autonomy_tier === "tier1" && (
                            <Banner
                              status="info"
                              title="Inactive while in Tier 1 (human-only)"
                              description="Upgrade Autonomy Tier above to tier2 or tier3 to activate automated approvals."
                            />
                          )}
                          <Switch
                            label="Auto-approve verified Step 2/3 follow-ups"
                            value={cfg.auto_approve_verified_followups ?? false}
                            onChange={(v) => setCfg({ ...cfg, auto_approve_verified_followups: v })}
                          />
                          <Switch
                            label="Auto-open validated root SEO PRs (robots.txt, llms.txt, ai-catalog.json)"
                            value={cfg.auto_approve_root_seo_prs ?? false}
                            onChange={(v) => setCfg({ ...cfg, auto_approve_root_seo_prs: v })}
                          />
                          <Switch
                            label="Auto-open Funnel 3 GitHub awesome-* draft PRs"
                            value={cfg.auto_execute_awesome_draft_prs ?? false}
                            onChange={(v) => setCfg({ ...cfg, auto_execute_awesome_draft_prs: v })}
                          />
                          <Switch
                            label="Auto-create Funnel 10 canonical syndication drafts"
                            value={cfg.auto_execute_canonical_syndication_drafts ?? false}
                            onChange={(v) =>
                              setCfg({ ...cfg, auto_execute_canonical_syndication_drafts: v })
                            }
                          />
                          <Switch
                            label="Auto-approve curated brand profiles & safe directories (Tier 2/3)"
                            value={cfg.funnel_auto_approve_safe_directories ?? false}
                            onChange={(v) =>
                              setCfg({ ...cfg, funnel_auto_approve_safe_directories: v })
                            }
                          />
                          <Switch
                            label="Scheduler auto-discover every 6h across active funnels"
                            value={cfg.funnel_auto_discover_enabled ?? true}
                            onChange={(v) => setCfg({ ...cfg, funnel_auto_discover_enabled: v })}
                          />

                          <Divider />
                          <Heading level={4}>Quiet Hours Schedule (America/Los_Angeles)</Heading>
                          <Switch
                            label="Enforce overnight Quiet Hours window"
                            value={cfg.quiet_hours_enabled ?? false}
                            onChange={(v) => setCfg({ ...cfg, quiet_hours_enabled: v })}
                          />
                          <Grid columns={{ minWidth: 200, max: 2 }} gap={3}>
                            <NumberInput
                              label="Quiet Hours Start (0–23 PT)"
                              min={0}
                              max={23}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.quiet_hours_start_hour ?? 22}
                              onChange={(val) => setCfg({ ...cfg, quiet_hours_start_hour: val })}
                            />
                            <NumberInput
                              label="Quiet Hours End (0–23 PT)"
                              min={0}
                              max={23}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.quiet_hours_end_hour ?? 7}
                              onChange={(val) => setCfg({ ...cfg, quiet_hours_end_hour: val })}
                            />
                          </Grid>
                        </FormLayout>
                      </VStack>
                    )}
                  </Card>
                </>
              )}

              {/* TILE 2: Workspaces & OAuth */}
              {selectedTile === "workspaces" && (
                <>
                  {cfg && (
                    <Card padding={5} elevation="low">
                      <VStack gap={3}>
                        <HStack justify="between" align="center" wrap="wrap" gap={2}>
                          <Heading level={3}>OTP Verification Mailbox Selector</Heading>
                          <Button
                            variant="primary"
                            size="sm"
                            isLoading={saving}
                            label="Save OTP Mailbox"
                            onClick={() => void handleSaveRuntimeConfig()}
                          />
                        </HStack>
                        <Selector
                          label="Mailbox Account used by Browser-Use for Email OTP / Magic-Link Logins"
                          options={[
                            { value: "", label: "Auto-select (BrandKit support_email -> outreach)" },
                            ...workspaces
                              .filter(
                                (w) =>
                                  w.status === "active" &&
                                  (w.account_role === "outreach" || w.account_role === "both")
                              )
                              .map((w) => ({
                                value: w.label,
                                label: `${w.label} (${w.email_address})`,
                              })),
                          ]}
                          value={cfg.browser_use_otp_account_label ?? ""}
                          onChange={(val) =>
                            setCfg({
                              ...cfg,
                              browser_use_otp_account_label: val ? val : null,
                            })
                          }
                        />
                      </VStack>
                    </Card>
                  )}
                  <WorkspacesView embedded onNotify={onNotify} />
                </>
              )}

              {/* TILE 3: Deliverability & Suppression */}
              {selectedTile === "deliverability" && (
                <>
                  <Card padding={5} elevation="low">
                    {!cfg ? (
                      <LoadingState text="Loading deliverability settings..." />
                    ) : (
                      <VStack gap={4}>
                        <HStack justify="between" align="center" wrap="wrap" gap={2}>
                          <VStack gap={0.5}>
                            <Heading level={3}>Warmup Caps &amp; Sellbird Verification Policy</Heading>
                            <Text type="supporting" color="secondary">
                              {verifierStatus
                                ? `Providers: ${verifierStatus.api_providers.join(", ") || "Keyless MX"} · Daily Quota: ${verifierStatus.daily_quota.used}/${verifierStatus.daily_quota.limit}`
                                : "Deliverability rules enforced on all outbound outreach"}
                            </Text>
                          </VStack>
                          <Button
                            variant="primary"
                            size="sm"
                            isLoading={saving}
                            label={saving ? "Saving..." : "Save Deliverability Policy"}
                            onClick={() => void handleSaveRuntimeConfig()}
                          />
                        </HStack>
                        <Divider />
                        <FormLayout>
                          <Grid columns={{ minWidth: 190, max: 3 }} gap={3}>
                            <NumberInput
                              label="Domain Cooldown"
                              units="days"
                              min={1}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.domain_cooldown_days}
                              onChange={(val) => setCfg({ ...cfg, domain_cooldown_days: val })}
                            />
                            <NumberInput
                              label="Max Contacts / Domain"
                              min={1}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.max_contacts_per_domain}
                              onChange={(val) => setCfg({ ...cfg, max_contacts_per_domain: val })}
                            />
                            <NumberInput
                              label="Bounce Breaker"
                              units="%"
                              min={0.1}
                              step={0.1}
                              value={cfg.bounce_rate_breaker_pct}
                              onChange={(val) => setCfg({ ...cfg, bounce_rate_breaker_pct: val })}
                            />
                            <NumberInput
                              label="Min Send Gap"
                              units="sec"
                              min={10}
                              isIntegerOnly
                              value={cfg.min_send_gap_seconds}
                              onChange={(val) => setCfg({ ...cfg, min_send_gap_seconds: val })}
                            />
                            <NumberInput
                              label="Max Send Gap"
                              units="sec"
                              min={10}
                              isIntegerOnly
                              value={cfg.max_send_gap_seconds}
                              onChange={(val) => setCfg({ ...cfg, max_send_gap_seconds: val })}
                            />
                            <NumberInput
                              label="Follow-up Wait"
                              units="days"
                              min={1}
                              isIntegerOnly
                              value={cfg.followup_wait_days}
                              onChange={(val) => setCfg({ ...cfg, followup_wait_days: val })}
                            />
                          </Grid>

                          <Divider />
                          <Switch
                            label='Require Sellbird "verified" status before approving/sending cold outreach'
                            value={cfg.require_verified_to_send ?? true}
                            onChange={(v) => setCfg({ ...cfg, require_verified_to_send: v })}
                          />
                          <Switch
                            label='Allow "risky" catch-all domain sends when verified mailbox probe is unavailable'
                            value={cfg.allow_risky_catchall ?? false}
                            onChange={(v) => setCfg({ ...cfg, allow_risky_catchall: v })}
                          />
                          <Switch
                            label='Allow high-confidence "mailto" guesses on Google Workspace / M365'
                            value={cfg.allow_high_confidence_mailto_guess ?? false}
                            onChange={(v) =>
                              setCfg({ ...cfg, allow_high_confidence_mailto_guess: v })
                            }
                          />
                          <Slider
                            label="Minimum Deliverability Score for Mailto Guess"
                            min={0}
                            max={1}
                            step={0.05}
                            value={cfg.min_guess_deliverability_score ?? 0.75}
                            valueDisplay="text"
                            formatValue={(v) => `${Math.round(v * 100)}% (${v.toFixed(2)})`}
                            onChange={(val: number) =>
                              setCfg({ ...cfg, min_guess_deliverability_score: val })
                            }
                          />
                          <Switch
                            label='Allow "pattern_guess" emails without Tier 2 verification (not recommended)'
                            value={cfg.allow_pattern_guess_send ?? false}
                            onChange={(v) => setCfg({ ...cfg, allow_pattern_guess_send: v })}
                          />
                        </FormLayout>
                      </VStack>
                    )}
                  </Card>

                  <QueriesSuppressionView embedded mode="suppression" onNotify={onNotify} />
                </>
              )}

              {/* TILE 4: Browser Agent, Funnels & Proxy */}
              {selectedTile === "browser" && (
                <>
                  <Card padding={5} elevation="low">
                    {!cfg ? (
                      <LoadingState text="Loading browser-use config..." />
                    ) : (
                      <VStack gap={4}>
                        <HStack justify="between" align="center" wrap="wrap" gap={2}>
                          <Heading level={3}>Browser-Use LLM Agent &amp; Funnel Daily Caps</Heading>
                          <Button
                            variant="primary"
                            size="sm"
                            isLoading={saving}
                            label={saving ? "Saving..." : "Save Browser & Funnel Caps"}
                            onClick={() => void handleSaveRuntimeConfig()}
                          />
                        </HStack>
                        <Divider />
                        {browserQuota && (
                          <Banner
                            status={browserQuota.llm_configured ? "info" : "warning"}
                            title={
                              browserQuota.llm_configured
                                ? `Active Agent: ${browserQuota.provider} · ${browserQuota.model ?? "gemini-2.5-flash"}`
                                : "Missing .env LLM Key (OAS_BROWSER_USE_LLM_API_KEY / OAS_LLM_API_KEY)"
                            }
                            description={`Mode: ${browserQuota.mode ?? "agent"} · Vision: ${
                              browserQuota.vision_enabled ? "on" : "off"
                            } · Workspace OTP: ${browserQuota.otp_enabled ? "on" : "off"} · Interactive Handoff: ${
                              browserQuota.interactive_handoff_available ? "available" : "headless-only"
                            }`}
                          />
                        )}
                        <FormLayout>
                          <Switch
                            label="Enable browser-use LLM browsing tools (discovery, profiles, OTP signup)"
                            value={cfg.browser_use_enabled ?? true}
                            onChange={(v) => setCfg({ ...cfg, browser_use_enabled: v })}
                          />
                          <Switch
                            label="Unlimited browsing mode (bypass daily browser & funnel quotas)"
                            value={cfg.browser_use_unlimited ?? false}
                            onChange={(v) => setCfg({ ...cfg, browser_use_unlimited: v })}
                          />
                          <Switch
                            label="Run Chromium headlessly inside isolated subprocess"
                            value={cfg.browser_use_headless ?? true}
                            onChange={(v) => setCfg({ ...cfg, browser_use_headless: v })}
                          />
                          <Switch
                            label="Enable Vision Model for multi-step UI & CAPTCHA detection (no auto-solving)"
                            value={cfg.browser_use_vision_enabled ?? true}
                            onChange={(v) => setCfg({ ...cfg, browser_use_vision_enabled: v })}
                          />
                          <Switch
                            label="Enable scoped Google Workspace Gmail OTP & magic-link auto-retrieval"
                            value={cfg.browser_use_otp_enabled ?? true}
                            onChange={(v) => setCfg({ ...cfg, browser_use_otp_enabled: v })}
                          />
                          <Switch
                            label="Allow opt-in Vault-encrypted password generation for non-OTP signups"
                            value={cfg.browser_use_allow_password_signup ?? false}
                            onChange={(v) =>
                              setCfg({ ...cfg, browser_use_allow_password_signup: v })
                            }
                          />
                          <Switch
                            label="Auto-preview new browser/directory forms in Chromium"
                            value={cfg.funnel_auto_preview_enabled ?? true}
                            onChange={(v) => setCfg({ ...cfg, funnel_auto_preview_enabled: v })}
                          />
                          <Switch
                            label="Auto-execute approved funnel items during automation cycles"
                            value={cfg.funnel_auto_execute_approved ?? true}
                            onChange={(v) => setCfg({ ...cfg, funnel_auto_execute_approved: v })}
                          />

                          <Grid columns={{ minWidth: 200, max: 3 }} gap={3}>
                            <Selector
                              label="Browser Execution Mode"
                              options={BROWSER_MODE_OPTIONS}
                              value="agent"
                              onChange={(val) =>
                                setCfg({
                                  ...cfg,
                                  browser_use_mode: val as RuntimeConfig["browser_use_mode"],
                                })
                              }
                            />
                            <Selector
                              label="Browser-Use LLM Provider"
                              options={BROWSER_LLM_OPTIONS}
                              value={cfg.browser_use_llm_provider ?? "gemini"}
                              onChange={(val) =>
                                setCfg({
                                  ...cfg,
                                  browser_use_llm_provider:
                                    val as RuntimeConfig["browser_use_llm_provider"],
                                })
                              }
                            />
                            <TextInput
                              label="Browser-Use LLM Model"
                              value={cfg.browser_use_llm_model ?? "gemini-2.5-flash"}
                              onChange={(val) => setCfg({ ...cfg, browser_use_llm_model: val })}
                            />
                          </Grid>

                          <Grid columns={{ minWidth: 190, max: 4 }} gap={3}>
                            <NumberInput
                              label="Non-CAPTCHA Retries (0–5)"
                              min={0}
                              max={5}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.browser_use_non_captcha_max_retries ?? 2}
                              onChange={(val) =>
                                setCfg({ ...cfg, browser_use_non_captcha_max_retries: val })
                              }
                            />
                            <NumberInput
                              label="Session TTL (Hours)"
                              min={1}
                              max={720}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.browser_use_session_ttl_hours ?? 72}
                              onChange={(val) =>
                                setCfg({ ...cfg, browser_use_session_ttl_hours: val })
                              }
                            />
                            <NumberInput
                              label="Daily Browser Quota (0 = Unlim)"
                              min={0}
                              max={100000}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.browser_use_daily_limit ?? 15}
                              onChange={(val) => setCfg({ ...cfg, browser_use_daily_limit: val })}
                            />
                            <NumberInput
                              label="Funnel 0 Brand Profile / Day"
                              min={0}
                              max={100000}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.brand_profile_daily_limit ?? 15}
                              onChange={(val) => setCfg({ ...cfg, brand_profile_daily_limit: val })}
                            />
                            <NumberInput
                              label="Funnel 1 Directory / Day"
                              min={0}
                              max={100000}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.directory_daily_limit ?? 8}
                              onChange={(val) => setCfg({ ...cfg, directory_daily_limit: val })}
                            />
                            <NumberInput
                              label="Funnel 2 Contact Form / Day"
                              min={0}
                              max={100000}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.contact_form_daily_limit ?? 10}
                              onChange={(val) => setCfg({ ...cfg, contact_form_daily_limit: val })}
                            />
                            <NumberInput
                              label="Funnel 3 GitHub PR / Day"
                              min={0}
                              max={100000}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.github_pr_daily_limit ?? 3}
                              onChange={(val) => setCfg({ ...cfg, github_pr_daily_limit: val })}
                            />
                            <NumberInput
                              label="Funnel 6 Listicle / Day"
                              min={0}
                              max={100000}
                              isIntegerOnly
                              hasNumberSteppers
                              value={cfg.listicle_daily_limit ?? 10}
                              onChange={(val) => setCfg({ ...cfg, listicle_daily_limit: val })}
                            />
                          </Grid>
                        </FormLayout>
                      </VStack>
                    )}
                  </Card>

                  {/* Residential / Mobile Browser Proxy Card */}
                  <Card padding={5} elevation="low">
                    <VStack gap={4}>
                      <HStack justify="between" align="center" wrap="wrap" gap={2}>
                        <HStack gap={2} align="center">
                          <Icon icon={Wifi} size="sm" />
                          <VStack gap={0.5}>
                            <Heading level={3}>Browser Proxy (Residential / Mobile)</Heading>
                            <Text type="supporting" color="secondary">
                              Hot-swappable relay (:8888) for residential or mobile proxies without restarting Chromium
                            </Text>
                          </VStack>
                        </HStack>
                        {proxyCfg && (
                          <HStack gap={1.5} align="center" wrap="wrap">
                            <Badge
                              variant={proxyCfg.enabled ? "info" : "neutral"}
                              label={proxyCfg.enabled ? `Upstream: ${proxyCfg.label}` : "Direct Mode"}
                            />
                            <Badge
                              variant={proxyCfg.relay_reachable ? "success" : "warning"}
                              label={
                                proxyCfg.relay_reachable
                                  ? `Relay: ${proxyCfg.relay_mode}`
                                  : "Relay Offline"
                              }
                            />
                            {proxyCfg.last_tested_ip && (
                              <Badge
                                variant={proxyCfg.last_test_ok === false ? "error" : "success"}
                                label={`Exit IP: ${proxyCfg.last_tested_ip}`}
                              />
                            )}
                          </HStack>
                        )}
                      </HStack>
                      <Divider />
                      {!proxyCfg ? (
                        <LoadingState text="Loading browser proxy config..." />
                      ) : (
                        <VStack gap={4}>
                          <FormLayout>
                            <Switch
                              label="Route Shared Browser through Upstream Residential / Mobile Proxy"
                              value={proxyCfg.enabled}
                              onChange={(v) => setProxyCfg({ ...proxyCfg, enabled: v })}
                            />
                            <Switch
                              label="Fail Closed when Proxy Offline (recommended: prevent leaking server IP)"
                              value={proxyCfg.fail_closed}
                              onChange={(v) => setProxyCfg({ ...proxyCfg, fail_closed: v })}
                            />
                            <Grid columns={{ minWidth: 200, max: 3 }} gap={3}>
                              <TextInput
                                label="Proxy Label"
                                value={proxyCfg.label}
                                onChange={(val) => setProxyCfg({ ...proxyCfg, label: val })}
                              />
                              <Selector
                                label="Protocol"
                                options={PROXY_PROTOCOL_OPTIONS}
                                value={proxyCfg.protocol}
                                onChange={(val) =>
                                  setProxyCfg({
                                    ...proxyCfg,
                                    protocol: val as BrowserProxyConfig["protocol"],
                                  })
                                }
                              />
                              <NumberInput
                                label="Port"
                                min={1}
                                max={65535}
                                isIntegerOnly
                                value={proxyCfg.port}
                                onChange={(val) => setProxyCfg({ ...proxyCfg, port: val })}
                              />
                            </Grid>
                            <Grid columns={{ minWidth: 200, max: 3 }} gap={3}>
                              <TextInput
                                label="Proxy Host / Tunnel IP"
                                value={proxyCfg.host}
                                onChange={(val) => setProxyCfg({ ...proxyCfg, host: val })}
                              />
                              <TextInput
                                label={
                                  proxyCfg.username_masked
                                    ? `Username (saved: ${proxyCfg.username_masked})`
                                    : "Username (optional)"
                                }
                                value={proxyUsername}
                                onChange={setProxyUsername}
                              />
                              <TextInput
                                label={
                                  proxyCfg.has_credentials
                                    ? "Password (encrypted in Vault — leave blank to keep)"
                                    : "Password (optional)"
                                }
                                type="password"
                                value={proxyPassword}
                                onChange={setProxyPassword}
                              />
                            </Grid>
                            {proxyCfg.has_credentials && (
                              <Switch
                                label="Clear saved proxy credentials on save"
                                value={proxyClearCreds}
                                onChange={setProxyClearCreds}
                              />
                            )}
                            <TextInput
                              label="Bypass Upstream Hosts (comma-separated)"
                              value={proxyBypassInput}
                              onChange={setProxyBypassInput}
                            />
                          </FormLayout>

                          {proxyTestResult && (
                            <Banner
                              status={proxyTestResult.ok ? "success" : "error"}
                              container="section"
                              title={
                                proxyTestResult.ok
                                  ? `Proxy Verified (${proxyTestResult.mode}) · Exit IP: ${proxyTestResult.exit_ip}`
                                  : "Proxy Connection Test Failed"
                              }
                              description={
                                proxyTestResult.ok
                                  ? `Latency: ${proxyTestResult.latency_ms}ms`
                                  : proxyTestResult.error || "Upstream unreachable"
                              }
                            />
                          )}

                          <HStack gap={2} wrap="wrap">
                            <Button
                              variant="secondary"
                              size="sm"
                              isLoading={proxyTesting}
                              isDisabled={proxySaving}
                              icon={<Icon icon={ShieldCheck} size="xsm" />}
                              label={proxyTesting ? "Testing..." : "Test Proxy"}
                              onClick={() => void handleTestProxy()}
                            />
                            <Button
                              variant="primary"
                              size="sm"
                              isLoading={proxySaving}
                              isDisabled={proxyTesting}
                              label={proxySaving ? "Applying..." : "Save & Apply Live"}
                              onClick={() => void handleSaveProxy()}
                            />
                          </HStack>
                        </VStack>
                      )}
                    </VStack>
                  </Card>
                </>
              )}

              {/* TILE 5: Discovery & Queries */}
              {selectedTile === "discovery" && (
                <>
                  <QueriesSuppressionView embedded mode="discovery" onNotify={onNotify} />
                  {syncStatus?.site_profile && (
                    <Card padding={5} elevation="low">
                      <VStack gap={3}>
                        <Heading level={3}>Politeness &amp; Brand-Mention Exclusion Policy</Heading>
                        <Divider />
                        <Grid columns={{ minWidth: 220, max: 2 }} gap={3}>
                          <Section variant="muted" padding={3}>
                            <VStack gap={0.5}>
                              <Text type="supporting" color="secondary">
                                robots.txt Crawl Delay
                              </Text>
                              <Text type="large" weight="bold">
                                {syncStatus.site_profile.politeness_default_delay_seconds}s
                              </Text>
                            </VStack>
                          </Section>
                          <Section variant="muted" padding={3}>
                            <VStack gap={0.5}>
                              <Text type="supporting" color="secondary">
                                Excluded Self / Brand Domains
                              </Text>
                              <Text type="code">
                                {syncStatus.site_profile.brand_mention_exclude_domains.join(", ") ||
                                  "None"}
                              </Text>
                            </VStack>
                          </Section>
                        </Grid>
                      </VStack>
                    </Card>
                  )}
                </>
              )}

              {/* TILE 6: Brand Kit & Site Profile */}
              {selectedTile === "brand-kit" && (
                <BrandKitTile
                  siteProfile={syncStatus?.site_profile}
                  onNotify={onNotify}
                  onSaved={() => void load()}
                />
              )}

              {/* TILE 7: Analytics, Calendar & Sheets */}
              {selectedTile === "sync" && (
                <SyncBindingsTile
                  overviewComponents={overview?.components}
                  onNotify={onNotify}
                  onNavigate={onNavigate}
                />
              )}

              {/* TILE 8: System, Jobs & Audit */}
              {selectedTile === "system" && (
                <SystemAuditTile
                  audit={audit}
                  components={overview?.components ?? {}}
                  onReloadAudit={reloadAudit}
                  onNotify={onNotify}
                />
              )}
            </VStack>
          )}
        </LayoutContent>
      }
    />
  );
}
