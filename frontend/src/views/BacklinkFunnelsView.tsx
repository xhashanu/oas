import React, { useCallback, useEffect, useMemo, useState } from "react";
import { ColumnDef } from "@tanstack/react-table";
import {
  AlertTriangle,
  Ban,
  Bot,
  Camera,
  Check,
  CheckCircle2,
  ClipboardCopy,
  Compass,
  ExternalLink,
  Globe,
  KeyRound,
  Monitor,
  Palette,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
  Zap,
} from "lucide-react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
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
import { Link } from "@astryxdesign/core/Link";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Section } from "@astryxdesign/core/Section";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  BacklinkActionItem,
  BacklinkFunnelSummary,
  BacklinkStatsResponse,
} from "../api/client";
import { ActionPayloadInspector } from "../components/ActionPayloadInspector";
import { DataTable } from "../components/DataTable";
import { DataTableViewOptions } from "../components/DataTableViewOptions";
import { Sheet } from "../components/Sheet";
import {
  formatAuthStateLabel,
  formatTime,
  LoadingState,
  StatusBadge,
} from "../components/ui";
import { useViewOptions } from "../hooks/useViewOptions";

const STATUS_OPTIONS = [
  { value: "all", label: "All Statuses" },
  { value: "pending_approval", label: "Pending Approval" },
  { value: "needs_human_action", label: "Needs Human Action" },
  { value: "approved", label: "Approved" },
  { value: "submitted", label: "Submitted" },
  { value: "verified_live", label: "Verified Live" },
  { value: "failed", label: "Failed / Lost" },
  { value: "rejected", label: "Rejected" },
];

const FUNNEL_COLUMNS_META = [
  { id: "funnel", label: "Funnel" },
  { id: "target_domain", label: "Target" },
  { id: "site_access", label: "Site Access" },
  { id: "action_type", label: "Action Type" },
  { id: "status", label: "Status" },
  { id: "rel_attribute", label: "Rel" },
  { id: "verified_at", label: "Verification" },
];

const FUNNEL_PRESETS = [
  { id: "auto_ready", label: "Auto-Ready (Logged-In)" },
  { id: "human_queue", label: "Human Approval Queue" },
  { id: "needs_human", label: "Needs Human Action" },
  { id: "pending_approval", label: "Pending Approval" },
  { id: "ip_suspected", label: "IP Block Suspected" },
  { id: "verified_live", label: "Verified Live" },
  { id: "failed_lost", label: "Failed / Lost Links" },
];

const REL_OPTIONS = [
  { value: "dofollow", label: "dofollow" },
  { value: "nofollow", label: "nofollow" },
  { value: "canonical", label: "canonical" },
  { value: "ugc", label: "ugc" },
];

export function BacklinkFunnelsView({
  onNotify,
  initialIntent,
  onClearInitialIntent,
  onOpenLiveBrowser,
  onNavigate,
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  initialIntent?: { preset?: string; openDiscoverFunnel?: string; openBrandKit?: boolean } | null;
  onClearInitialIntent?: () => void;
  onOpenLiveBrowser?: (
    url: string,
    actionId?: number,
    opts?: { mode?: "load_human_queue"; includeFailed?: boolean }
  ) => void;
  onNavigate?: (tab: string) => void;
  embedded?: boolean;
}) {
  const [stats, setStats] = useState<BacklinkStatsResponse | null>(null);
  const [actions, setActions] = useState<BacklinkActionItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [funnelFilter, setFunnelFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");
  const [matrixMode, setMatrixMode] = useState<"cards" | "compact">("cards");
  const viewOpts = useViewOptions("oas.view.backlinks", { density: "compact", layout: "table" });

  // Discover modal
  const [showDiscover, setShowDiscover] = useState(false);
  const [discoverFunnel, setDiscoverFunnel] = useState("brand_profile");
  const [discoverTopic, setDiscoverTopic] = useState("online converter utilities");
  const [discoverToolSlug, setDiscoverToolSlug] = useState("");
  const [discoverSource, setDiscoverSource] = useState<"auto" | "browser_use" | "search">("auto");
  const [discoverLimit, setDiscoverLimit] = useState(8);
  const [discovering, setDiscovering] = useState(false);

  // Automation & Free Browser Tool modal
  const [automating, setAutomating] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [refreshingPayloads, setRefreshingPayloads] = useState(false);
  const [showBrowse, setShowBrowse] = useState(false);
  const [browseQueries, setBrowseQueries] = useState("submit tool online converter directory\nfree startup profile listing");
  const [browseTargetUrl, setBrowseTargetUrl] = useState("");
  const [browsePrompt, setBrowsePrompt] = useState("Inspect submission form fields and list requirements without submitting.");
  const [browsing, setBrowsing] = useState(false);
  const [browseResult, setBrowseResult] = useState<Record<string, unknown> | null>(null);

  // Inspector drawer
  const [selectedAction, setSelectedAction] = useState<BacklinkActionItem | null>(null);
  const [drawerTab, setDrawerTab] = useState<"payload" | "proof" | "handoff" | "timeline">("payload");
  const [payloadDraft, setPayloadDraft] = useState("{}");
  const [manualResultUrl, setManualResultUrl] = useState("");
  const [manualRel, setManualRel] = useState("dofollow");
  const [manualNotes, setManualNotes] = useState("");
  const [screenshotBlobUrl, setScreenshotBlobUrl] = useState<string | null>(null);
  const [showLightbox, setShowLightbox] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [sRes, aRes] = await Promise.all([
        api.getBacklinksStats(),
        api.listBacklinkActions({
          funnel: funnelFilter,
          status: statusFilter,
          limit: 200,
        }),
      ]);
      setStats(sRes);
      setActions(aRes.actions);
      setSelectedAction((prev) => {
        if (!prev) return prev;
        const fresh = aRes.actions.find((a) => a.id === prev.id);
        return fresh ?? prev;
      });
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load backlink funnels", "error");
    } finally {
      setLoading(false);
    }
  }, [funnelFilter, statusFilter, onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!initialIntent) return;
    if (initialIntent.preset) {
      viewOpts.setActivePreset(initialIntent.preset);
    }
    if (initialIntent.openDiscoverFunnel) {
      setDiscoverFunnel(initialIntent.openDiscoverFunnel);
      setShowDiscover(true);
    }
    if (initialIntent.openBrandKit) {
      onNavigate?.("settings?tile=brand-kit");
    }
    onClearInitialIntent?.();
  }, [initialIntent, onClearInitialIntent, onNavigate, viewOpts]);

  useEffect(() => {
    let revoked = false;
    let activeBlob: string | null = null;
    if (!selectedAction || !selectedAction.screenshot_path) {
      setScreenshotBlobUrl(null);
      return;
    }
    api
      .fetchBacklinkScreenshotBlobUrl(selectedAction.id)
      .then((blobUrl) => {
        if (revoked) {
          URL.revokeObjectURL(blobUrl);
          return;
        }
        activeBlob = blobUrl;
        setScreenshotBlobUrl(blobUrl);
      })
      .catch(() => {
        if (!revoked) setScreenshotBlobUrl(null);
      });
    return () => {
      revoked = true;
      if (activeBlob) URL.revokeObjectURL(activeBlob);
    };
  }, [selectedAction]);

  const openInspector = (row: BacklinkActionItem) => {
    setSelectedAction(row);
    setPayloadDraft(JSON.stringify(row.payload ?? {}, null, 2));
    setManualResultUrl(row.result_url || row.target_url);
    setManualRel(row.rel_attribute && ["dofollow", "nofollow", "canonical", "ugc"].includes(row.rel_attribute) ? row.rel_attribute : "dofollow");
    setManualNotes("");
    setDrawerTab(row.status === "needs_human_action" ? "handoff" : "payload");
  };

  const isIpSuspected = (a: BacklinkActionItem): boolean =>
    Boolean(a.payload?.ip_block_suspected);

  const autoReadyCount = useMemo(
    () =>
      actions.filter(
        (a) =>
          (a.domain_auth_state === "logged_in" ||
            a.domain_auth_state === "public_supported") &&
          !isIpSuspected(a)
      ).length,
    [actions]
  );

  const humanQueueCount = useMemo(
    () =>
      actions.filter(
        (a) =>
          a.status === "pending_approval" ||
          a.status === "needs_human_action" ||
          a.domain_auth_state === "unclassified" ||
          a.domain_auth_state === "login_required"
      ).length,
    [actions]
  );

  const needsHumanCount = useMemo(
    () => actions.filter((a) => a.status === "needs_human_action").length,
    [actions]
  );

  const ipSuspectedCount = useMemo(
    () =>
      actions.filter(
        (a) => isIpSuspected(a) || a.domain_auth_state === "blocked"
      ).length,
    [actions]
  );

  const displayedActions = useMemo(() => {
    const preset = viewOpts.options.activePreset;
    if (!preset) return actions;
    if (preset === "auto_ready") {
      return actions.filter(
        (a) =>
          (a.domain_auth_state === "logged_in" ||
            a.domain_auth_state === "public_supported") &&
          !isIpSuspected(a)
      );
    }
    if (preset === "human_queue") {
      return actions.filter(
        (a) =>
          a.status === "pending_approval" ||
          a.status === "needs_human_action" ||
          a.domain_auth_state === "unclassified" ||
          a.domain_auth_state === "login_required"
      );
    }
    if (preset === "ip_suspected") {
      return actions.filter(
        (a) => isIpSuspected(a) || a.domain_auth_state === "blocked"
      );
    }
    if (preset === "needs_human") {
      return actions.filter((a) => a.status === "needs_human_action");
    }
    if (preset === "pending_approval") {
      return actions.filter((a) => a.status === "pending_approval");
    }
    if (preset === "verified_live") {
      return actions.filter((a) => a.status === "verified_live");
    }
    if (preset === "failed_lost") {
      return actions.filter(
        (a) =>
          a.status === "failed" ||
          a.rel_attribute === "missing" ||
          a.rel_attribute === "unreachable"
      );
    }
    return actions;
  }, [actions, viewOpts.options.activePreset]);

  const handleDiscover = async (e: React.FormEvent) => {
    e.preventDefault();
    setDiscovering(true);
    try {
      const res = await api.discoverBacklinkFunnel({
        funnel: discoverFunnel,
        seed_topic: discoverTopic.trim() || "online converter utilities",
        limit: discoverLimit,
        tool_slug: discoverToolSlug.trim() || undefined,
        discovery_source: discoverSource,
      });
      if (!res.implemented) {
        onNotify(res.message || `Funnel '${res.funnel}' is scheduled for Phase ${res.phase}`);
      } else {
        onNotify(
          `Discovered ${res.created} new opportunity(ies) in ${res.funnel} (${res.deduplicated} deduped)`
        );
      }
      setShowDiscover(false);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Funnel discovery failed", "error");
    } finally {
      setDiscovering(false);
    }
  };

  const handleRunAutomation = async () => {
    setAutomating(true);
    try {
      const res = await api.runBacklinkAutomation({
        seed_topic: discoverTopic.trim() || "online converter utilities",
        tool_slug: discoverToolSlug.trim() || undefined,
        limit_per_funnel: 4,
        discovery_source: "auto",
        retry_failed: true,
      });
      onNotify(
        `Automation complete: ${res.discovered_created} discovered, ${res.previewed} previewed, ${res.approved} approved, ${res.executed} executed`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Automation cycle failed", "error");
    } finally {
      setAutomating(false);
    }
  };

  const handleRetryFailed = async () => {
    setRetrying(true);
    try {
      const res = await api.retryFailedBacklinkActions({
        funnel: funnelFilter === "all" ? undefined : funnelFilter,
        include_approved: true,
        execute_now: true,
      });
      onNotify(
        `Retried ${res.retried_count} action(s): ${res.executed_count} executed, ${res.errors.length} error(s)`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Retry failed actions error", "error");
    } finally {
      setRetrying(false);
    }
  };

  const handleExecuteNow = async (action: BacklinkActionItem) => {
    setBusyId(action.id);
    try {
      if (action.status === "failed") {
        const res = await api.retryFailedBacklinkActions({
          action_ids: [action.id],
          execute_now: true,
        });
        if (res.errors.length > 0) {
          throw new Error(res.errors[0].error);
        }
      } else {
        await api.executeBacklinkAction(action.id);
      }
      const fresh = await api.getBacklinkAction(action.id).catch(() => null);
      if (fresh) {
        setSelectedAction((prev) => (prev?.id === fresh.id ? fresh : prev));
      }
      if (fresh?.status === "needs_human_action") {
        onNotify(
          `Action #${action.id} needs human verification: ${fresh.needs_human_reason || "CAPTCHA or login required"}`
        );
        if (selectedAction?.id === action.id) {
          setDrawerTab("handoff");
        }
      } else if (fresh?.status === "failed") {
        onNotify(
          `Action #${action.id} failed: ${fresh.judgement?.failure_reason || fresh.judgement?.reasoning || fresh.needs_human_reason || "See logs for details"}`,
          "error"
        );
      } else {
        onNotify(
          action.status === "failed"
            ? `Retried & executed action #${action.id}`
            : `Executed action #${action.id}`
        );
      }
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Execution failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleEnableBrowserAutomation = async () => {
    try {
      await api.updateConfig({
        browser_use_enabled: true,
        browser_use_driver: "auto",
        browser_use_daily_limit: 0,
      });
      onNotify("Enabled 3-driver browser automation (.env LLM, Hermes MCP & Owner)");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to enable browser-use", "error");
    }
  };

  const handleFreeBrowseSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBrowsing(true);
    try {
      const queries = browseQueries
        .split("\n")
        .map((q) => q.trim())
        .filter(Boolean);
      const res = await api.browseFreeBacklinks({
        target_url: browseTargetUrl.trim() || undefined,
        queries: browseTargetUrl.trim() ? undefined : queries,
        task_prompt: browsePrompt.trim() || undefined,
        limit: 12,
      });
      setBrowseResult(res);
      onNotify("Free browser-use run completed");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Free browser run failed", "error");
    } finally {
      setBrowsing(false);
    }
  };

  const handleApprove = async (action: BacklinkActionItem, withEditedPayload = false) => {
    setBusyId(action.id);
    try {
      let parsedPayload: Record<string, unknown> | undefined;
      if (withEditedPayload) {
        const parsed = JSON.parse(payloadDraft) as unknown;
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          throw new Error("Payload must be a valid JSON object");
        }
        parsedPayload = parsed as Record<string, unknown>;
      }
      const res = await api.approveBacklinkAction(action.id, {
        payload: parsedPayload,
        enqueue_execution: true,
      });
      setSelectedAction(res.action);
      setPayloadDraft(JSON.stringify(res.action.payload ?? {}, null, 2));
      onNotify(`Approved action #${action.id} and queued execution`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Approval failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleSavePayload = async (parsedPayload: Record<string, unknown>) => {
    if (!selectedAction) return;
    setBusyId(selectedAction.id);
    try {
      const updated = await api.updateBacklinkActionPayload(selectedAction.id, parsedPayload);
      setSelectedAction(updated);
      setPayloadDraft(JSON.stringify(updated.payload ?? {}, null, 2));
      onNotify(`Saved v2 payload for action #${updated.id}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save payload", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleRegeneratePayload = async (siteType?: string) => {
    if (!selectedAction) return;
    setBusyId(selectedAction.id);
    try {
      const updated = await api.refreshBacklinkActionPayload(selectedAction.id, {
        regenerate: true,
        site_type: siteType || undefined,
      });
      setSelectedAction(updated);
      setPayloadDraft(JSON.stringify(updated.payload ?? {}, null, 2));
      onNotify(`Generated fresh v2 payload for action #${updated.id}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to regenerate payload", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleStartOver = async (action: BacklinkActionItem, clearSession = false) => {
    setBusyId(action.id);
    try {
      const res = await api.startOverBacklinkAction(action.id, {
        target_status: "pending_approval",
        regenerate_payload: true,
        clear_domain_session: clearSession,
        enqueue_execution: false,
      });
      setSelectedAction(res.action);
      setPayloadDraft(JSON.stringify(res.action.payload ?? {}, null, 2));
      setManualResultUrl(res.action.target_url);
      setDrawerTab("payload");
      onNotify(
        `Reset action #${action.id} from ${res.previous_status} to pending_approval with fresh v2 payload` +
          (clearSession ? " (domain session cleared)" : "")
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Start over failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleRefreshOldPayloads = async () => {
    setRefreshingPayloads(true);
    try {
      const res = await api.refreshOldBacklinkPayloads({
        funnel: funnelFilter !== "all" ? funnelFilter : undefined,
        only_legacy_v1: false,
        regenerate: false,
      });
      if (selectedAction) {
        const matched = res.actions.find((a) => a.id === selectedAction.id);
        if (matched) {
          setSelectedAction(matched);
          setPayloadDraft(JSON.stringify(matched.payload ?? {}, null, 2));
        }
      }
      onNotify(
        `Refreshed ${res.updated_count} action payload(s) to v2` +
          (res.errors.length > 0 ? ` (${res.errors.length} error(s))` : "")
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Bulk payload refresh failed", "error");
    } finally {
      setRefreshingPayloads(false);
    }
  };

  const handlePreviewBrowser = async (action: BacklinkActionItem) => {
    setBusyId(action.id);
    try {
      const updated = await api.previewBacklinkAction(action.id);
      setSelectedAction(updated);
      setDrawerTab(updated.status === "needs_human_action" ? "handoff" : "proof");
      onNotify(`Browser preview completed (${updated.status})`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Browser preview failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleReject = async (action: BacklinkActionItem) => {
    setBusyId(action.id);
    try {
      const updated = await api.rejectBacklinkAction(action.id, "Rejected from dashboard");
      setSelectedAction(updated);
      onNotify(`Rejected action #${action.id}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Reject failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleCompleteManual = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedAction) return;
    setBusyId(selectedAction.id);
    try {
      const res = await api.completeManualBacklinkAction(selectedAction.id, {
        result_url: manualResultUrl.trim() || undefined,
        rel_attribute: manualRel,
        notes: manualNotes.trim() || undefined,
      });
      setSelectedAction(res.action);
      onNotify(
        `Marked #${selectedAction.id} submitted (${res.scheduled_verify_jobs} link_verify jobs scheduled)`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Manual completion failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleStartHandoffBrowser = async (action: BacklinkActionItem) => {
    setBusyId(action.id);
    try {
      const res = await api.startBacklinkHandoffBrowser(action.id);
      onNotify(
        res.already_active
          ? `Interactive Chrome is already open for ${action.target_domain}`
          : `Opened interactive Chrome for ${action.target_domain}. Solve CAPTCHA/login, then click Save Session & Resume.`
      );
      await load();
      const fresh = await api.getBacklinkAction(action.id).catch(() => null);
      if (fresh) setSelectedAction(fresh);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to open interactive browser", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleCompleteHandoffBrowser = async (action: BacklinkActionItem) => {
    setBusyId(action.id);
    try {
      const res = await api.completeBacklinkHandoffBrowser(action.id, true);
      if (res.action) setSelectedAction(res.action);
      onNotify(`Saved session and resumed action #${action.id} (${res.action?.status ?? "done"})`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Handoff completion failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleResumeAction = async (action: BacklinkActionItem) => {
    setBusyId(action.id);
    try {
      const res = await api.resumeBacklinkAction(action.id, false);
      if (res.action) setSelectedAction(res.action);
      onNotify(`Resumed action #${action.id} (${res.action?.status ?? "done"})`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Resume failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleCopyCredentials = async (action: BacklinkActionItem) => {
    setBusyId(action.id);
    try {
      const creds = await api.revealBacklinkCredentials(action.id);
      await navigator.clipboard.writeText(
        `Domain: ${creds.target_domain}\nUsername: ${creds.username}\nPassword: ${creds.password}`
      );
      onNotify(`Copied portal credentials for ${creds.target_domain} to clipboard`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to reveal credentials", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleClearDomainSession = async (domain: string) => {
    try {
      await api.clearBacklinkSession(domain);
      onNotify(`Cleared saved browser session for ${domain}`);
      await load();
      if (selectedAction) {
        const fresh = await api.getBacklinkAction(selectedAction.id).catch(() => null);
        if (fresh) setSelectedAction(fresh);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to clear domain session", "error");
    }
  };

  const handleVerifyLive = async (action: BacklinkActionItem) => {
    setBusyId(action.id);
    try {
      const res = await api.verifyBacklinkAction(action.id);
      onNotify(
        `Verified #${action.id}: ${String(res.rel_attribute ?? res.status ?? "checked")}`
      );
      await load();
      const fresh = await api.getBacklinkAction(action.id).catch(() => null);
      if (fresh) {
        setSelectedAction((prev) => (prev?.id === fresh.id ? fresh : prev));
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Verification failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleMarkLoggedIn = async (action: BacklinkActionItem) => {
    if (!action.domain_id) {
      onNotify("No canonical TargetDomain linked for this action yet", "error");
      return;
    }
    setBusyId(action.id);
    try {
      await api.classifyDomain(action.domain_id, {
        auth_state: "logged_in",
        auto_run_supported: true,
        notes: "Classified Logged-In & Supported from Backlink Funnels",
      });
      onNotify(`Marked ${action.target_domain} as Logged-In & Auto-Supported`);
      await load();
      const fresh = await api.getBacklinkAction(action.id).catch(() => null);
      if (fresh) {
        setSelectedAction((prev) => (prev?.id === fresh.id ? fresh : prev));
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to classify domain", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleOmitActionDomain = async (
    action: BacklinkActionItem,
    reason: "ip_blocked" | "discarded" = "ip_blocked"
  ) => {
    setBusyId(action.id);
    try {
      const res = action.domain_id
        ? await api.omitDomain(action.domain_id, {
            reason,
            notes: `Omitted from Backlink Action #${action.id}`,
          })
        : await api.omitDomainByName({
            domain_or_url: action.target_domain,
            reason,
            notes: `Omitted from Backlink Action #${action.id}`,
          });
      onNotify(
        `Omitted ${res.domain.domain} (${res.rejected_actions} actions, ${res.closed_tabs.length} tab(s) closed)`
      );
      if (selectedAction?.id === action.id) {
        setSelectedAction(null);
      }
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to omit domain", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleBulk = async (
    rows: BacklinkActionItem[],
    operation: "approve" | "reject" | "verify" | "retry",
    clearSelection: () => void
  ) => {
    const filtered =
      operation === "approve"
        ? rows.filter((r) => r.status === "pending_approval" || r.status === "discovered")
        : operation === "retry"
          ? rows.filter((r) => r.status === "failed" || r.status === "approved")
          : rows;
    if (filtered.length === 0) {
      onNotify("No eligible rows selected for this bulk action", "error");
      return;
    }
    try {
      const res = await api.bulkBacklinkActions({
        action_ids: filtered.map((r) => r.id),
        operation,
      });
      onNotify(`Bulk ${operation}: ${res.processed} processed, ${res.failed} failed`);
      clearSelection();
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Bulk operation failed", "error");
    }
  };

  const copyPreparedFields = async () => {
    if (!selectedAction) return;
    try {
      await navigator.clipboard.writeText(JSON.stringify(selectedAction.payload ?? {}, null, 2));
      onNotify("Prepared fields copied to clipboard");
    } catch {
      onNotify("Clipboard copy blocked by browser", "error");
    }
  };

  const columns = useMemo<ColumnDef<BacklinkActionItem, unknown>[]>(
    () => [
      {
        accessorKey: "funnel",
        header: "Funnel",
        cell: ({ row }) => (
          <Badge variant="info" label={row.original.funnel} />
        ),
      },
      {
        accessorKey: "target_domain",
        header: "Target Domain & URL",
        cell: ({ row }) => (
          <VStack gap={0}>
            <Text type="label">{row.original.target_domain}</Text>
            <Text type="supporting" color="secondary">
              {row.original.result_url || row.original.target_url}
            </Text>
          </VStack>
        ),
      },
      {
        id: "site_access",
        header: "Site Access",
        cell: ({ row }) => {
          const authState = row.original.domain_auth_state || "unclassified";
          return (
            <HStack gap={1} align="center" wrap="wrap">
              <StatusBadge value={authState} />
              {row.original.domain_auto_run_supported && (
                <Badge variant="success" label="Auto" />
              )}
              {Boolean(row.original.payload?.ip_block_suspected) && (
                <Badge variant="error" label="IP Block Suspected" />
              )}
            </HStack>
          );
        },
      },
      {
        accessorKey: "action_type",
        header: "Action Type",
        cell: ({ row }) => <Badge variant="neutral" label={row.original.action_type} />,
      },
      {
        accessorKey: "status",
        header: "Status",
        cell: ({ row }) => (
          <HStack gap={1} align="center">
            <StatusBadge value={row.original.status} />
            {row.original.needs_human_reason && (
              <Badge variant="warning" label={row.original.needs_human_reason} />
            )}
          </HStack>
        ),
      },
      {
        accessorKey: "rel_attribute",
        header: "Rel",
        cell: ({ row }) =>
          row.original.rel_attribute ? (
            <StatusBadge value={row.original.rel_attribute} />
          ) : (
            <Text type="supporting" color="secondary">
              —
            </Text>
          ),
      },
      {
        accessorKey: "verified_at",
        header: "Verification",
        cell: ({ row }) => (
          <VStack gap={0}>
            <Text type="supporting" hasTabularNumbers>
              {row.original.verified_at ? formatTime(row.original.verified_at) : "Pending"}
            </Text>
            <Text type="supporting" color="secondary" hasTabularNumbers>
              Checks: {row.original.link_check_count}
            </Text>
          </VStack>
        ),
      },
    ],
    []
  );

  const funnelOptions = useMemo(() => {
    const base = [{ value: "all", label: "All 11 Funnels" }];
    for (const fn of stats?.funnels ?? []) {
      base.push({ value: fn.funnel, label: `${fn.label} (P${fn.phase})` });
    }
    return base;
  }, [stats]);

  const discoverFunnelOptions = useMemo(
    () =>
      (stats?.funnels ?? [])
        .filter((f) => f.implemented)
        .map((f) => ({ value: f.funnel, label: f.label })),
    [stats]
  );

  const chartData = useMemo(
    () =>
      (stats?.funnels ?? []).map((f) => ({
        name: f.funnel.replace("_", " "),
        dofollow: f.dofollow,
        nofollow: f.nofollow,
        canonical: f.canonical,
        pending: f.pending_approval + f.needs_human_action + f.submitted,
      })),
    [stats]
  );

  if (loading && !stats) {
    return <LoadingState text="Loading 11-funnel backlink & profile engine..." />;
  }

  const totals = stats?.totals;
  const bQuota = stats?.browser_quota;

  const funnelHeaderActions = (
    <HStack gap={2} align="center" wrap="wrap">
      {onNavigate && (
        <Button
          variant="secondary"
          size="sm"
          icon={<Palette className="w-3.5 h-3.5" />}
          label="Brand Kit (Settings)"
          onClick={() => onNavigate("settings?tile=brand-kit")}
        />
      )}
      {onOpenLiveBrowser && (totals?.needs_human_action ?? 0) > 0 && (
        <Button
          variant="primary"
          size="sm"
          icon={<Monitor className="w-3.5 h-3.5" />}
          label={`Load Needs-Human Tabs (${totals?.needs_human_action})`}
          onClick={() => onOpenLiveBrowser("", undefined, { mode: "load_human_queue" })}
        />
      )}
      {onOpenLiveBrowser && (
        <Button
          variant="secondary"
          size="sm"
          icon={<Monitor className="w-3.5 h-3.5" />}
          label="Open Live Browser"
          onClick={() => onOpenLiveBrowser("")}
        />
      )}
      <Button
        variant="secondary"
        size="sm"
        icon={<Globe className="w-3.5 h-3.5" />}
        label="Browser-Use LLM Tool"
        onClick={() => setShowBrowse(true)}
      />
      <Button
        variant="secondary"
        size="sm"
        isLoading={refreshingPayloads}
        icon={<RefreshCw className="w-3.5 h-3.5" />}
        label="Refresh Old Payloads"
        onClick={() => void handleRefreshOldPayloads()}
      />
      <Button
        variant="secondary"
        size="sm"
        isLoading={retrying}
        icon={<RotateCcw className="w-3.5 h-3.5" />}
        label={`Retry Failed${(totals?.failed ?? 0) > 0 ? ` (${totals?.failed})` : ""}`}
        onClick={() => void handleRetryFailed()}
      />
      <Button
        variant="secondary"
        size="sm"
        isLoading={automating}
        icon={<Zap className="w-3.5 h-3.5" />}
        label="Run Automation"
        onClick={() => void handleRunAutomation()}
      />
      <Button
        variant="secondary"
        size="sm"
        icon={<RefreshCw className="w-3.5 h-3.5" />}
        label="Refresh"
        onClick={() => void load()}
      />
      <Button
        variant="primary"
        size="sm"
        icon={<Compass className="w-3.5 h-3.5" />}
        label="Discover Opportunities"
        onClick={() => setShowDiscover(true)}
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
                <Heading level={1}>Backlink Funnels (11-Channel Engine)</Heading>
                <Text type="supporting" color="secondary">
                  Profile making, LLM-guided browser-use discovery &amp; Workspace OTP login, tool submissions &amp; live link verification
                </Text>
              </VStack>
              {funnelHeaderActions}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={5}>
            {embedded && <HStack justify="end">{funnelHeaderActions}</HStack>}
            {/* Top Bento Strip */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5">
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Verified Live Links
                  </Text>
                  <Text type="display-2" weight="bold" color="primary" hasTabularNumbers>
                    {totals?.verified_live ?? 0}
                  </Text>
                  <HStack gap={1} wrap="wrap">
                    <Badge variant="success" label={`dofollow ${totals?.dofollow ?? 0}`} />
                    <Badge variant="info" label={`nofollow ${totals?.nofollow ?? 0}`} />
                    <Badge variant="purple" label={`canonical ${totals?.canonical ?? 0}`} />
                  </HStack>
                </VStack>
              </Card>

              <ClickableCard
                label="Filter pending approval actions"
                padding={4}
                elevation="low"
                onClick={() => viewOpts.setActivePreset("pending_approval")}
              >
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Pending Approval
                  </Text>
                  <Text type="display-2" weight="bold" color="accent" hasTabularNumbers>
                    {totals?.pending_approval ?? 0}
                  </Text>
                  <Text type="supporting" color="secondary">
                    Click to filter review queue
                  </Text>
                </VStack>
              </ClickableCard>

              <ClickableCard
                label="Filter needs human action"
                padding={4}
                elevation="low"
                onClick={() => viewOpts.setActivePreset("needs_human")}
              >
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Needs Human Action
                  </Text>
                  <Text type="display-2" weight="bold" color="accent" hasTabularNumbers>
                    {totals?.needs_human_action ?? 0}
                  </Text>
                  <Text type="supporting" color="secondary">
                    CAPTCHA / OAuth login handoffs
                  </Text>
                </VStack>
              </ClickableCard>

              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Browser Quota ({bQuota?.driver ?? "auto"} · {bQuota?.provider ?? "auto"})
                  </Text>
                  <Text type="display-2" weight="bold" color="primary" hasTabularNumbers>
                    {bQuota?.unlimited
                      ? `Unlimited (${bQuota.used ?? 0} today)`
                      : `${bQuota?.used ?? 0} / ${bQuota?.daily_limit ?? 0}`}
                  </Text>
                  <HStack gap={1} align="center" wrap="wrap">
                    <Badge
                      variant={bQuota?.enabled ? "success" : "error"}
                      label={
                        !bQuota?.enabled
                          ? "Disabled"
                          : bQuota.unlimited
                            ? "Unlimited"
                            : "Enabled"
                      }
                    />
                    <Badge
                      variant={bQuota?.llm_configured ? "success" : "warning"}
                      label={bQuota?.llm_configured ? ".env LLM Key OK" : "Hermes / Manual Only"}
                    />
                    {bQuota?.hermes_mcp_ready && <Badge variant="info" label="Hermes MCP" />}
                    {bQuota?.owner_live_browser_enabled && (
                      <Badge variant="info" label="Live Browser" />
                    )}
                    {bQuota?.otp_enabled && <Badge variant="info" label="Workspace OTP" />}
                    <Text type="supporting" color="secondary" hasTabularNumbers>
                      Cost: ${(totals?.cost_usd ?? 0).toFixed(4)}
                    </Text>
                    {!bQuota?.enabled && (
                      <Button
                        variant="secondary"
                        size="sm"
                        label="Enable Browser"
                        onClick={() => void handleEnableBrowserAutomation()}
                      />
                    )}
                  </HStack>
                </VStack>
              </Card>
            </div>

            {/* 11-Funnel Matrix + Conversion Chart */}
            <Card padding={5} elevation="low">
              <VStack gap={4}>
                <HStack justify="between" align="center" wrap="wrap" gap={2}>
                  <VStack gap={0.5}>
                    <Heading level={3}>11-Funnel Acquisition &amp; Profile Matrix</Heading>
                    <Text type="supporting" color="secondary">
                      Brand profile making, directories, forms, GitHub PRs, embeds, PRs, dev marketplaces &amp; strict .env LLM browser-use automation
                    </Text>
                  </VStack>
                  <SegmentedControl
                    label="Matrix layout"
                    size="sm"
                    value={matrixMode}
                    onChange={(val) => setMatrixMode(val as "cards" | "compact")}
                  >
                    <SegmentedControlItem value="cards" label="Cards" />
                    <SegmentedControlItem value="compact" label="Compact Chart" />
                  </SegmentedControl>
                </HStack>
                <Divider />

                {matrixMode === "cards" ? (
                  <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-5 gap-3">
                    {(stats?.funnels ?? []).map((fn: BacklinkFunnelSummary) => (
                      <Card key={fn.funnel} padding={3} elevation="none">
                        <VStack gap={2}>
                          <HStack justify="between" align="center">
                            <Badge
                              variant={fn.implemented ? "success" : "neutral"}
                              label={`Phase ${fn.phase}`}
                            />
                            <Badge variant="neutral" label={`${fn.used_today} today`} />
                          </HStack>
                          <Text type="label">{fn.label}</Text>
                          <HStack gap={1} wrap="wrap">
                            <Badge variant="neutral" label={`Total ${fn.total}`} />
                            <Badge variant="success" label={`Live ${fn.verified_live}`} />
                            {fn.needs_human_action > 0 && (
                              <Badge variant="warning" label={`Human ${fn.needs_human_action}`} />
                            )}
                          </HStack>
                          <HStack justify="between" align="center">
                            <Button
                              variant="secondary"
                              size="sm"
                              label="Filter"
                              onClick={() => setFunnelFilter(fn.funnel)}
                            />
                            {fn.implemented && (
                              <Button
                                variant="primary"
                                size="sm"
                                label="Discover"
                                onClick={() => {
                                  setDiscoverFunnel(fn.funnel);
                                  setShowDiscover(true);
                                }}
                              />
                            )}
                          </HStack>
                        </VStack>
                      </Card>
                    ))}
                  </div>
                ) : (
                  <div className="h-64 min-h-64 w-full">
                    <ResponsiveContainer width="100%" height="100%">
                      <BarChart data={chartData} layout="vertical" margin={{ left: 24, right: 16 }}>
                        <CartesianGrid strokeDasharray="3 3" opacity={0.18} />
                        <XAxis type="number" allowDecimals={false} />
                        <YAxis dataKey="name" type="category" width={140} tick={{ fontSize: 11 }} />
                        <Tooltip />
                        <Bar dataKey="dofollow" stackId="a" fill="#16a34a" />
                        <Bar dataKey="nofollow" stackId="a" fill="#0284c7" />
                        <Bar dataKey="canonical" stackId="a" fill="#7c3aed" />
                        <Bar dataKey="pending" stackId="a" fill="#d97706" />
                      </BarChart>
                    </ResponsiveContainer>
                  </div>
                )}
              </VStack>
            </Card>

            {/* Action Queue */}
            <Card padding={5} elevation="low">
              <VStack gap={3}>
                <HStack justify="between" align="center" wrap="wrap" gap={2}>
                  <VStack gap={1}>
                    <Heading level={3}>Backlink Action Queue ({displayedActions.length})</Heading>
                    <SegmentedControl
                      label="Queue Segment"
                      size="sm"
                      value={viewOpts.options.activePreset || "all"}
                      onChange={(val) => viewOpts.setActivePreset(val === "all" ? null : val)}
                    >
                      <SegmentedControlItem value="all" label={`All (${actions.length})`} />
                      <SegmentedControlItem value="auto_ready" label={`Auto-Ready (${autoReadyCount})`} />
                      <SegmentedControlItem value="human_queue" label={`Human Queue (${humanQueueCount})`} />
                      <SegmentedControlItem value="needs_human" label={`Needs Human (${needsHumanCount})`} />
                      <SegmentedControlItem value="ip_suspected" label={`IP Blocked (${ipSuspectedCount})`} />
                    </SegmentedControl>
                  </VStack>
                  <HStack gap={2} align="center" wrap="wrap">
                    <Selector
                      label="Funnel"
                      options={funnelOptions}
                      value={funnelFilter}
                      onChange={(val) => setFunnelFilter(val)}
                    />
                    <Selector
                      label="Status"
                      options={STATUS_OPTIONS}
                      value={statusFilter}
                      onChange={(val) => setStatusFilter(val)}
                    />
                    <DataTableViewOptions
                      density={viewOpts.options.density}
                      onDensityChange={viewOpts.setDensity}
                      layout={viewOpts.options.layout}
                      onLayoutChange={viewOpts.setLayout}
                      columns={FUNNEL_COLUMNS_META}
                      columnVisibility={viewOpts.options.columnVisibility}
                      onToggleColumn={viewOpts.toggleColumn}
                      presets={FUNNEL_PRESETS}
                      activePreset={viewOpts.options.activePreset}
                      onSelectPreset={viewOpts.setActivePreset}
                      onReset={viewOpts.resetOptions}
                    />
                  </HStack>
                </HStack>

                {viewOpts.options.layout === "cards" ? (
                  <Grid columns={{ minWidth: 290, max: 3 }} gap={3}>
                    {displayedActions.map((act) => (
                      <ClickableCard
                        key={act.id}
                        label={`Inspect backlink action ${act.target_domain}`}
                        padding={4}
                        elevation="low"
                        onClick={() => openInspector(act)}
                      >
                        <VStack gap={2}>
                          <HStack justify="between" align="center">
                            <Badge variant="info" label={act.funnel} />
                            <StatusBadge value={act.status} />
                          </HStack>
                          <Text type="label">{act.target_domain}</Text>
                          <Text type="supporting" color="secondary">
                            {act.result_url || act.target_url}
                          </Text>
                          <HStack gap={1} align="center">
                            <Badge variant="neutral" label={act.action_type} />
                            {act.rel_attribute && <StatusBadge value={act.rel_attribute} />}
                          </HStack>
                        </VStack>
                      </ClickableCard>
                    ))}
                    {displayedActions.length === 0 && (
                      <EmptyState
                        title="No backlink actions match current filters"
                        description="Run Discover Opportunities or clear your active preset."
                        isCompact
                      />
                    )}
                  </Grid>
                ) : (
                  <DataTable
                    data={displayedActions}
                    columns={columns}
                    getRowId={(r) => String(r.id)}
                    enableRowSelection
                    density={viewOpts.tableDensity}
                    columnVisibility={viewOpts.options.columnVisibility}
                    onColumnVisibilityChange={viewOpts.setColumnVisibility}
                    onRowClick={openInspector}
                    searchPlaceholder="Filter by domain, URL, or handoff reason..."
                    renderBulkActions={(selectedRows, clear) => (
                      <HStack gap={2} align="center">
                        <Button
                          variant="primary"
                          size="sm"
                          icon={<Check className="w-3.5 h-3.5" />}
                          label="Approve Selected"
                          onClick={() => void handleBulk(selectedRows, "approve", clear)}
                        />
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<RotateCcw className="w-3.5 h-3.5" />}
                          label="Retry Selected"
                          onClick={() => void handleBulk(selectedRows, "retry", clear)}
                        />
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<ShieldCheck className="w-3.5 h-3.5" />}
                          label="Re-verify Live Links"
                          onClick={() => void handleBulk(selectedRows, "verify", clear)}
                        />
                        <Button
                          variant="destructive"
                          size="sm"
                          icon={<X className="w-3.5 h-3.5" />}
                          label="Reject Selected"
                          onClick={() => void handleBulk(selectedRows, "reject", clear)}
                        />
                      </HStack>
                    )}
                  />
                )}
              </VStack>
            </Card>
          </VStack>

          {/* Discover Modal */}
          <Dialog
            isOpen={showDiscover}
            onOpenChange={setShowDiscover}
            width={520}
            purpose="form"
            padding={0}
          >
            <form onSubmit={(e) => void handleDiscover(e)}>
              <Layout
                height="auto"
                header={
                  <DialogHeader
                    title="Discover Backlink Opportunities"
                    subtitle="Run live web-search discovery for the selected funnel"
                    onOpenChange={setShowDiscover}
                    hasDivider
                  />
                }
                content={
                  <LayoutContent padding={4}>
                    <FormLayout>
                      <Selector
                        label="Target Funnel"
                        options={discoverFunnelOptions}
                        value={discoverFunnel}
                        onChange={(val) => setDiscoverFunnel(val)}
                      />
                      <TextInput
                        label="Seed Topic / Tool Niche"
                        isRequired
                        placeholder="online json formatter, pdf converter, unit calculator"
                        value={discoverTopic}
                        onChange={(val) => setDiscoverTopic(val)}
                      />
                      <TextInput
                        label="Specific Tool Slug (optional — for individual tool submissions)"
                        placeholder="e.g. pdf-to-jpg (leave blank for main domain)"
                        value={discoverToolSlug}
                        onChange={(val) => setDiscoverToolSlug(val)}
                      />
                      <Selector
                        label="Discovery Engine"
                        options={[
                          { value: "auto", label: "Auto (Curated Seeds + Search + Browser-Use LLM)" },
                          { value: "browser_use", label: "Browser-Use LLM Agent Only (.env key)" },
                          { value: "search", label: "Web Search APIs Only" },
                        ]}
                        value={discoverSource}
                        onChange={(val) =>
                          setDiscoverSource(val as "auto" | "browser_use" | "search")
                        }
                      />
                      <NumberInput
                        label="Max Candidates"
                        min={1}
                        max={25}
                        isIntegerOnly
                        hasNumberSteppers
                        value={discoverLimit}
                        onChange={(val) => setDiscoverLimit(val)}
                      />
                    </FormLayout>
                  </LayoutContent>
                }
                footer={
                  <LayoutFooter hasDivider>
                    <HStack justify="end" gap={2}>
                      <Button
                        type="button"
                        variant="secondary"
                        label="Cancel"
                        onClick={() => setShowDiscover(false)}
                      />
                      <Button
                        type="submit"
                        variant="primary"
                        isLoading={discovering}
                        label={discovering ? "Discovering..." : "Run Discovery"}
                      />
                    </HStack>
                  </LayoutFooter>
                }
              />
            </form>
          </Dialog>

          {/* Free Unlimited Browser-Use Discovery & Inspection Modal */}
          <Dialog
            isOpen={showBrowse}
            onOpenChange={setShowBrowse}
            width={620}
            purpose="form"
            padding={0}
          >
            <form onSubmit={(e) => void handleFreeBrowseSubmit(e)}>
              <Layout
                height="auto"
                header={
                  <DialogHeader
                    title="Browser-Use LLM Agent Tool"
                    subtitle="Run browser-use LLM discovery or live form/OTP inspection using the .env LLM key"
                    onOpenChange={setShowBrowse}
                    hasDivider
                  />
                }
                content={
                  <LayoutContent padding={4}>
                    <VStack gap={3}>
                      <FormLayout>
                        <TextInput
                          label="Target URL to Inspect (leave blank to search by queries below)"
                          type="url"
                          placeholder="https://example.com/submit"
                          value={browseTargetUrl}
                          onChange={(val) => setBrowseTargetUrl(val)}
                        />
                        <TextArea
                          label="Discovery Search Queries (one per line when Target URL is blank)"
                          rows={3}
                          value={browseQueries}
                          onChange={(val) => setBrowseQueries(val)}
                        />
                        <TextInput
                          label="Inspection Prompt"
                          value={browsePrompt}
                          onChange={(val) => setBrowsePrompt(val)}
                        />
                      </FormLayout>
                      {browseResult && (
                        <Section variant="muted" padding={3}>
                          <VStack gap={2}>
                            <Heading level={4}>Browser Output</Heading>
                            <pre className="max-h-60 overflow-auto text-xs whitespace-pre-wrap">
                              {JSON.stringify(browseResult, null, 2)}
                            </pre>
                          </VStack>
                        </Section>
                      )}
                    </VStack>
                  </LayoutContent>
                }
                footer={
                  <LayoutFooter hasDivider>
                    <HStack justify="end" gap={2}>
                      <Button
                        type="button"
                        variant="secondary"
                        label="Close"
                        onClick={() => setShowBrowse(false)}
                      />
                      <Button
                        type="submit"
                        variant="primary"
                        isLoading={browsing}
                        label={browsing ? "Browsing..." : "Run Free Browser"}
                      />
                    </HStack>
                  </LayoutFooter>
                }
              />
            </form>
          </Dialog>

          {/* 4-Tab Action Inspector Drawer */}
          <Sheet
            open={selectedAction !== null}
            onOpenChange={(open) => {
              if (!open) setSelectedAction(null);
            }}
            title={
              selectedAction
                ? `Action #${selectedAction.id} · ${selectedAction.target_domain}`
                : "Backlink Action"
            }
            subtitle={selectedAction?.target_url}
            widthClass="sm:max-w-4xl"
          >
            {selectedAction && (
              <VStack gap={4}>
                <HStack justify="between" align="center" wrap="wrap" gap={2}>
                  <HStack gap={1.5} align="center" wrap="wrap">
                    <Badge variant="info" label={selectedAction.funnel} />
                    <StatusBadge value={selectedAction.status} />
                    {selectedAction.domain_auth_state && (
                      <StatusBadge
                        value={selectedAction.domain_auth_state}
                      />
                    )}
                    {selectedAction.domain_auto_run_supported && (
                      <Badge variant="success" label="Auto-Run Supported" />
                    )}
                    {Boolean(selectedAction.payload?.ip_block_suspected) && (
                      <Badge variant="error" label="IP Block Suspected" />
                    )}
                    {selectedAction.rel_attribute && (
                      <StatusBadge value={selectedAction.rel_attribute} />
                    )}
                    {selectedAction.domain_session?.has_storage_state ? (
                      <Badge
                        variant="success"
                        label={
                          selectedAction.domain_session.expires_at
                            ? `Session Saved • Exp ${formatTime(selectedAction.domain_session.expires_at)}`
                            : "Session Saved"
                        }
                      />
                    ) : (
                      <Badge variant="neutral" label="No Domain Session" />
                    )}
                  </HStack>
                  <HStack gap={1.5} align="center" wrap="wrap">
                    {selectedAction.domain_id && onNavigate && (
                      <Button
                        variant="secondary"
                        size="sm"
                        icon={<ExternalLink className="w-3.5 h-3.5" />}
                        label="Open Workspace"
                        onClick={() => onNavigate(`domains/${selectedAction.domain_id}`)}
                      />
                    )}
                    {selectedAction.domain_id &&
                      selectedAction.domain_auth_state !== "logged_in" && (
                        <Button
                          variant="secondary"
                          size="sm"
                          isLoading={busyId === selectedAction.id}
                          icon={<CheckCircle2 className="w-3.5 h-3.5" />}
                          label={`Mark Logged-In (${formatAuthStateLabel(selectedAction.domain_auth_state)})`}
                          onClick={() => void handleMarkLoggedIn(selectedAction)}
                        />
                      )}
                    {selectedAction.domain_auth_state !== "blocked" && (
                      <Button
                        variant="destructive"
                        size="sm"
                        isLoading={busyId === selectedAction.id}
                        icon={<Ban className="w-3.5 h-3.5" />}
                        label="Omit / IP Blocked"
                        onClick={() => void handleOmitActionDomain(selectedAction, "ip_blocked")}
                      />
                    )}
                    {(selectedAction.action_type === "browser_form" ||
                      selectedAction.action_type === "directory_submit" ||
                      selectedAction.action_type === "profile_create") && (
                      <Button
                        variant="secondary"
                        size="sm"
                        isLoading={busyId === selectedAction.id}
                        icon={<Camera className="w-3.5 h-3.5" />}
                        label="Dry-Run Preview"
                        onClick={() => void handlePreviewBrowser(selectedAction)}
                      />
                    )}
                    {(selectedAction.status === "approved" ||
                      selectedAction.status === "failed") && (
                      <Button
                        variant="primary"
                        size="sm"
                        isLoading={busyId === selectedAction.id}
                        icon={<Play className="w-3.5 h-3.5" />}
                        label={selectedAction.status === "failed" ? "Retry Execute" : "Execute Now"}
                        onClick={() => void handleExecuteNow(selectedAction)}
                      />
                    )}
                    <Button
                      variant="secondary"
                      size="sm"
                      isLoading={busyId === selectedAction.id}
                      icon={<RotateCcw className="w-3.5 h-3.5" />}
                      label="Start Over"
                      onClick={() => void handleStartOver(selectedAction, false)}
                    />
                    {(selectedAction.domain_session?.has_storage_state ||
                      selectedAction.domain_session?.has_portal_creds) && (
                      <Button
                        variant="secondary"
                        size="sm"
                        isLoading={busyId === selectedAction.id}
                        icon={<RotateCcw className="w-3.5 h-3.5" />}
                        label="Start Over + Clear Session"
                        onClick={() => void handleStartOver(selectedAction, true)}
                      />
                    )}
                    <Button
                      variant="secondary"
                      size="sm"
                      isLoading={busyId === selectedAction.id}
                      icon={<ShieldCheck className="w-3.5 h-3.5" />}
                      label="Verify Live"
                      onClick={() => void handleVerifyLive(selectedAction)}
                    />
                    {(selectedAction.status === "pending_approval" ||
                      selectedAction.status === "discovered") && (
                      <>
                        <Button
                          variant="destructive"
                          size="sm"
                          isDisabled={busyId === selectedAction.id}
                          label="Reject"
                          onClick={() => void handleReject(selectedAction)}
                        />
                        <Button
                          variant="primary"
                          size="sm"
                          isLoading={busyId === selectedAction.id}
                          icon={<Sparkles className="w-3.5 h-3.5" />}
                          label="Approve & Queue"
                          onClick={() => void handleApprove(selectedAction, true)}
                        />
                      </>
                    )}
                  </HStack>
                </HStack>

                <TabList
                  value={drawerTab}
                  onChange={(val) =>
                    setDrawerTab(val as "payload" | "proof" | "handoff" | "timeline")
                  }
                  hasDivider
                >
                  <Tab value="payload" label="Review & Payload" />
                  <Tab value="proof" label="Proof & Judgement" />
                  <Tab value="handoff" label="Human Handoff" />
                  <Tab value="timeline" label="Log & Audit Timeline" />
                </TabList>

                {drawerTab === "payload" && (
                  <ActionPayloadInspector
                    action={selectedAction}
                    payloadDraft={payloadDraft}
                    onPayloadDraftChange={setPayloadDraft}
                    onSavePayload={handleSavePayload}
                    onRegeneratePayload={handleRegeneratePayload}
                    isSaving={busyId === selectedAction.id}
                    isRegenerating={busyId === selectedAction.id}
                  />
                )}

                {drawerTab === "proof" && (
                  <VStack gap={4}>
                    {screenshotBlobUrl ? (
                      <VStack gap={2}>
                        <HStack justify="between" align="center">
                          <Heading level={4}>Authenticated Proof Screenshot</Heading>
                          <Button
                            variant="secondary"
                            size="sm"
                            label="Zoom Lightbox"
                            onClick={() => setShowLightbox(true)}
                          />
                        </HStack>
                        <img
                          src={screenshotBlobUrl}
                          alt={`Proof screenshot for action ${selectedAction.id}`}
                          className="max-h-72 w-full rounded border object-contain cursor-pointer"
                          onClick={() => setShowLightbox(true)}
                        />
                      </VStack>
                    ) : (
                      <EmptyState
                        title="No proof screenshot captured yet"
                        description='Run "Dry-Run Preview" or execute via sandboxed browser-use to capture proof.'
                        isCompact
                      />
                    )}

                    <Section variant="muted" padding={3}>
                      <VStack gap={2}>
                        <HStack justify="between" align="center">
                          <HStack gap={1.5} align="center">
                            <Bot className="w-4 h-4" />
                            <Heading level={4}>browser-use 1.0 Judgement</Heading>
                          </HStack>
                          <HStack gap={1.5}>
                            <Badge
                              variant="neutral"
                              label={`Steps: ${selectedAction.steps_taken}`}
                            />
                            <Badge
                              variant="neutral"
                              label={`Cost: $${selectedAction.cost_usd.toFixed(4)}`}
                            />
                          </HStack>
                        </HStack>

                        {selectedAction.judgement ? (
                          <VStack gap={1.5}>
                            <HStack gap={1.5} wrap="wrap">
                              <Badge
                                variant={selectedAction.judgement.success ? "success" : "warning"}
                                label={`success=${String(Boolean(selectedAction.judgement.success))}`}
                              />
                              {selectedAction.judgement.captcha && (
                                <Badge variant="warning" label="CAPTCHA Flagged" />
                              )}
                              {selectedAction.judgement.prompt_injection && (
                                <Badge variant="error" label="Prompt Injection Detected" />
                              )}
                            </HStack>
                            {selectedAction.judgement.failure_reason && (
                              <Text type="supporting" color="secondary">
                                Failure reason: {selectedAction.judgement.failure_reason}
                              </Text>
                            )}
                            {selectedAction.judgement.gotchas && (
                              <Text type="code">
                                Gotchas:{" "}
                                {Array.isArray(selectedAction.judgement.gotchas)
                                  ? selectedAction.judgement.gotchas.join("; ")
                                  : String(selectedAction.judgement.gotchas)}
                              </Text>
                            )}
                          </VStack>
                        ) : (
                          <Text type="supporting" color="secondary">
                            No browser-use judgement recorded for this action.
                          </Text>
                        )}
                      </VStack>
                    </Section>
                  </VStack>
                )}

                {drawerTab === "handoff" && (
                  <form onSubmit={(e) => void handleCompleteManual(e)}>
                    <VStack gap={3}>
                      {selectedAction.status === "needs_human_action" && (
                        <Banner
                          status="warning"
                          container="card"
                          title={`Human Handoff Required (${selectedAction.needs_human_reason ?? "manual_check"})`}
                          description={
                            selectedAction.last_paused_url
                              ? `Paused at ${selectedAction.last_paused_url}. Complete CAPTCHA / login in a visible browser, then Save Session & Resume or mark submitted below.`
                              : "Complete CAPTCHA / login directly in your browser, paste the resulting live URL below, and mark submitted to schedule +3d/+14d/+30d verification."
                          }
                        />
                      )}

                      <Section variant="muted" padding={3}>
                        <VStack gap={2}>
                          <HStack justify="between" align="center" wrap="wrap" gap={2}>
                            <HStack gap={1.5} align="center" wrap="wrap">
                              <Badge
                                variant={
                                  selectedAction.domain_session?.has_storage_state ? "success" : "neutral"
                                }
                                label={
                                  selectedAction.domain_session?.has_storage_state
                                    ? "Domain Session Saved"
                                    : "No Saved Session"
                                }
                              />
                              {(selectedAction.otp_attempts_used ?? 0) > 0 && (
                                <Badge
                                  variant="info"
                                  label={`OTP Polls: ${selectedAction.otp_attempts_used}`}
                                />
                              )}
                            </HStack>
                            {selectedAction.domain_session && (
                              <Button
                                type="button"
                                variant="secondary"
                                size="sm"
                                icon={<Trash2 className="w-3.5 h-3.5" />}
                                label="Clear Domain Session"
                                onClick={() =>
                                  void handleClearDomainSession(selectedAction.target_domain)
                                }
                              />
                            )}
                          </HStack>

                          <HStack gap={2} wrap="wrap">
                            {onOpenLiveBrowser && (
                              <Button
                                type="button"
                                variant="primary"
                                size="sm"
                                icon={<Monitor className="w-3.5 h-3.5" />}
                                label="Open in Live Browser"
                                onClick={() => {
                                  const target =
                                    selectedAction.last_paused_url || selectedAction.target_url;
                                  const aid = selectedAction.id;
                                  setSelectedAction(null);
                                  onOpenLiveBrowser(target, aid);
                                }}
                              />
                            )}
                            <span
                              title={
                                !(
                                  selectedAction.interactive_handoff_available ??
                                  stats?.browser_quota?.interactive_handoff_available
                                )
                                  ? "Interactive headful browser requires a local GUI display and OAS_BROWSER_USE_ALLOW_INTERACTIVE_HANDOFF=true"
                                  : undefined
                              }
                            >
                              <Button
                                type="button"
                                variant="secondary"
                                size="sm"
                                isDisabled={
                                  !(
                                    selectedAction.interactive_handoff_available ??
                                    stats?.browser_quota?.interactive_handoff_available
                                  ) || busyId === selectedAction.id
                                }
                                icon={<Globe className="w-3.5 h-3.5" />}
                                label={
                                  selectedAction.interactive_handoff_active
                                    ? "Interactive Browser Open"
                                    : "Open Interactive Browser"
                                }
                                onClick={() => void handleStartHandoffBrowser(selectedAction)}
                              />
                            </span>
                            {selectedAction.interactive_handoff_active && (
                              <Button
                                type="button"
                                variant="primary"
                                size="sm"
                                isLoading={busyId === selectedAction.id}
                                icon={<Play className="w-3.5 h-3.5" />}
                                label="Save Session & Resume"
                                onClick={() => void handleCompleteHandoffBrowser(selectedAction)}
                              />
                            )}
                            {(selectedAction.status === "needs_human_action" ||
                              selectedAction.status === "approved" ||
                              selectedAction.status === "failed") && (
                              <Button
                                type="button"
                                variant="primary"
                                size="sm"
                                isLoading={busyId === selectedAction.id}
                                icon={<RotateCcw className="w-3.5 h-3.5" />}
                                label="Resume Automation"
                                onClick={() => void handleResumeAction(selectedAction)}
                              />
                            )}
                            {selectedAction.domain_session?.has_portal_creds && (
                              <Button
                                type="button"
                                variant="secondary"
                                size="sm"
                                isLoading={busyId === selectedAction.id}
                                icon={<KeyRound className="w-3.5 h-3.5" />}
                                label="Copy Portal Credentials"
                                onClick={() => void handleCopyCredentials(selectedAction)}
                              />
                            )}
                            <Button
                              type="button"
                              variant="secondary"
                              size="sm"
                              icon={<ClipboardCopy className="w-3.5 h-3.5" />}
                              label="Copy Prepared Fields"
                              onClick={() => void copyPreparedFields()}
                            />
                            <Link
                              href={selectedAction.last_paused_url || selectedAction.target_url}
                              isExternalLink
                            >
                              <HStack gap={1} align="center">
                                <ExternalLink className="w-3.5 h-3.5" />
                                <Text type="label">Open Target Portal</Text>
                              </HStack>
                            </Link>
                          </HStack>

                          {selectedAction.interactive_handoff_active && (
                            <Banner
                              status="info"
                              container="card"
                              title="Interactive Chrome Window Active"
                              description="Complete the CAPTCHA or login in the open Chrome window, keep Chrome open, and click Save Session & Resume so automation continues directly inside that solved browser tab."
                            />
                          )}
                          {!(
                            selectedAction.interactive_handoff_available ??
                            stats?.browser_quota?.interactive_handoff_available
                          ) && (
                            <Text type="supporting" color="secondary">
                              Interactive browser launch is unavailable on headless hosts—complete verification in your external browser and click Resume Automation or Mark Manually Submitted.
                            </Text>
                          )}
                        </VStack>
                      </Section>

                      <FormLayout>
                        <TextInput
                          label="Submitted / Result URL"
                          type="url"
                          value={manualResultUrl}
                          onChange={(val) => setManualResultUrl(val)}
                        />
                        <Selector
                          label="Expected Rel Attribute"
                          options={REL_OPTIONS}
                          value={manualRel}
                          onChange={(val) => setManualRel(val)}
                        />
                        <TextArea
                          label="Handoff Notes (optional)"
                          rows={2}
                          value={manualNotes}
                          onChange={(val) => setManualNotes(val)}
                        />
                      </FormLayout>

                      <HStack justify="end">
                        <Button
                          type="submit"
                          variant="primary"
                          isLoading={busyId === selectedAction.id}
                          icon={<AlertTriangle className="w-3.5 h-3.5" />}
                          label="Mark Manually Submitted"
                        />
                      </HStack>
                    </VStack>
                  </form>
                )}

                {drawerTab === "timeline" && (
                  <VStack gap={2}>
                    {(selectedAction.execution_log ?? []).map((entry, idx) => (
                      <Section key={idx} variant="muted" padding={2}>
                        <VStack gap={0.5}>
                          <HStack justify="between">
                            <Text type="label">{String(entry.event ?? "event")}</Text>
                            <Text type="supporting" color="secondary" hasTabularNumbers>
                              {formatTime(String(entry.ts ?? ""))}
                            </Text>
                          </HStack>
                          <Text type="code" color="secondary">
                            {JSON.stringify(entry)}
                          </Text>
                        </VStack>
                      </Section>
                    ))}
                    {(!selectedAction.execution_log || selectedAction.execution_log.length === 0) && (
                      <EmptyState title="No execution log entries yet" isCompact />
                    )}
                  </VStack>
                )}
              </VStack>
            )}
          </Sheet>

          {/* Screenshot Lightbox */}
          <Dialog
            isOpen={showLightbox}
            onOpenChange={setShowLightbox}
            width={920}
            purpose="info"
            padding={0}
          >
            <Layout
              height="auto"
              header={
                <DialogHeader
                  title={`Proof Screenshot · Action #${selectedAction?.id ?? ""}`}
                  onOpenChange={setShowLightbox}
                  hasDivider
                />
              }
              content={
                <LayoutContent padding={4}>
                  {screenshotBlobUrl && (
                    <img
                      src={screenshotBlobUrl}
                      alt="Full size proof screenshot"
                      className="max-h-[75vh] w-full object-contain"
                    />
                  )}
                </LayoutContent>
              }
            />
          </Dialog>
        </LayoutContent>
      }
    />
  );
}
