import React, { useCallback, useEffect, useMemo, useState } from "react";
import { ColumnDef } from "@tanstack/react-table";
import {
  Ban,
  Bot,
  Camera,
  Check,
  CheckCircle2,
  Compass,
  ExternalLink,
  Globe,
  Monitor,
  Play,
  RefreshCw,
  RotateCcw,
  Settings,
  ShieldCheck,
  Sparkles,
  X,
  Zap,
} from "lucide-react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { AspectRatio } from "@astryxdesign/core/AspectRatio";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { ClickableCard } from "@astryxdesign/core/ClickableCard";
import { Collapsible } from "@astryxdesign/core/Collapsible";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { MoreMenu } from "@astryxdesign/core/MoreMenu";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { Section } from "@astryxdesign/core/Section";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { StatusDot } from "@astryxdesign/core/StatusDot";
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
import { HumanActionGuide } from "../components/HumanActionGuide";
import { Sheet } from "../components/Sheet";
import {
  formatAuthStateLabel,
  formatTime,
  LoadingState,
  StatusBadge,
} from "../components/ui";
import { useViewOptions } from "../hooks/useViewOptions";
import {
  formatActionTypeLabel,
  formatFunnelLabel,
  formatHumanReasonLabel,
} from "../utils/plainLabels";

const STATUS_OPTIONS = [
  { value: "all", label: "All tasks" },
  { value: "pending_approval", label: "Waiting for approval" },
  { value: "needs_human_action", label: "Needs your help" },
  { value: "approved", label: "Ready to run" },
  { value: "submitted", label: "Submitted — checking link" },
  { value: "verified_live", label: "Link is live" },
  { value: "failed", label: "Could not finish" },
  { value: "rejected", label: "Skipped" },
];

const FUNNEL_COLUMNS_META = [
  { id: "funnel", label: "Channel" },
  { id: "target_domain", label: "Website" },
  { id: "site_access", label: "Website Access" },
  { id: "action_type", label: "Task Type" },
  { id: "status", label: "Status" },
  { id: "rel_attribute", label: "Link Type" },
  { id: "verified_at", label: "Live Check" },
];

const FUNNEL_PRESETS = [
  { id: "auto_ready", label: "Ready for Auto-Run" },
  { id: "human_queue", label: "Needs Review or Help" },
  { id: "needs_human", label: "Needs Your Help" },
  { id: "pending_approval", label: "Waiting for Approval" },
  { id: "ip_suspected", label: "Site Blocked Automation" },
  { id: "verified_live", label: "Link Is Live" },
  { id: "failed_lost", label: "Could Not Finish / Lost" },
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
      setDrawerTab("payload");
      onNotify(
        `Reset task #${action.id} for fresh review` +
          (clearSession ? " (website session cleared)" : "")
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

  const handleSubmitManualResult = async (data: {
    resultUrl: string;
    relAttribute: string;
    notes: string;
  }) => {
    if (!selectedAction) return;
    setBusyId(selectedAction.id);
    try {
      const res = await api.completeManualBacklinkAction(selectedAction.id, {
        result_url: data.resultUrl.trim() || undefined,
        rel_attribute: data.relAttribute,
        notes: data.notes.trim() || undefined,
      });
      setSelectedAction(res.action);
      onNotify(
        `Marked ${selectedAction.target_domain} submitted (${res.scheduled_verify_jobs} verification check(s) scheduled)`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not mark task submitted", "error");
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
          : `Opened interactive Chrome for ${action.target_domain}. Complete sign-in or security checks, then click Save & Continue.`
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
      onNotify(`Saved session and resumed task for ${action.target_domain}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not resume from interactive browser", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleResumeAction = async (action: BacklinkActionItem) => {
    setBusyId(action.id);
    try {
      const res = await api.resumeBacklinkAction(action.id, false);
      if (res.action) setSelectedAction(res.action);
      onNotify(`Resumed task for ${action.target_domain}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Resume failed", "error");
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
    reason: "ip_blocked" | "broken_site" | "discarded" = "ip_blocked"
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

  const columns = useMemo<ColumnDef<BacklinkActionItem, unknown>[]>(
    () => [
      {
        accessorKey: "funnel",
        header: "Channel",
        cell: ({ row }) => (
          <Text type="supporting" color="secondary">
            {formatFunnelLabel(row.original.funnel)}
          </Text>
        ),
      },
      {
        accessorKey: "target_domain",
        header: "Website",
        cell: ({ row }) => (
          <VStack gap={0}>
            <Text type="label">{row.original.target_domain}</Text>
            <Text type="supporting" color="secondary" maxLines={1}>
              {row.original.result_url || row.original.target_url}
            </Text>
          </VStack>
        ),
      },
      {
        id: "site_access",
        header: "Website Access",
        cell: ({ row }) => {
          const authState = row.original.domain_auth_state || "unclassified";
          return (
            <HStack gap={1.5} align="center" wrap="wrap">
              <StatusDot
                variant={
                  authState === "logged_in" || authState === "public_supported"
                    ? "success"
                    : authState === "blocked"
                      ? "error"
                      : "neutral"
                }
                label={formatAuthStateLabel(authState)}
              />
              <Text type="supporting">{formatAuthStateLabel(authState)}</Text>
              {Boolean(row.original.payload?.ip_block_suspected) && (
                <Badge variant="error" label="Site blocked" />
              )}
            </HStack>
          );
        },
      },
      {
        accessorKey: "action_type",
        header: "Task Type",
        cell: ({ row }) => (
          <Text type="supporting" color="secondary">
            {formatActionTypeLabel(row.original.action_type)}
          </Text>
        ),
      },
      {
        accessorKey: "status",
        header: "Status",
        cell: ({ row }) => (
          <VStack gap={0}>
            <StatusBadge value={row.original.status} />
            {row.original.needs_human_reason && (
              <Text type="supporting" color="secondary">
                {formatHumanReasonLabel(row.original.needs_human_reason)}
              </Text>
            )}
          </VStack>
        ),
      },
      {
        accessorKey: "rel_attribute",
        header: "Link Type",
        cell: ({ row }) =>
          row.original.rel_attribute ? (
            <StatusBadge value={row.original.rel_attribute} />
          ) : (
            <Text type="supporting" color="secondary">
              Pending
            </Text>
          ),
      },
      {
        accessorKey: "verified_at",
        header: "Live Check",
        cell: ({ row }) => (
          <VStack gap={0}>
            <Text type="supporting" hasTabularNumbers>
              {row.original.verified_at ? formatTime(row.original.verified_at) : "Not checked"}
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
    const base = [{ value: "all", label: "All 11 channels" }];
    for (const fn of stats?.funnels ?? []) {
      base.push({ value: fn.funnel, label: formatFunnelLabel(fn.funnel) || fn.label });
    }
    return base;
  }, [stats]);

  const discoverFunnelOptions = useMemo(
    () =>
      (stats?.funnels ?? [])
        .filter((f) => f.implemented)
        .map((f) => ({ value: f.funnel, label: formatFunnelLabel(f.funnel) || f.label })),
    [stats]
  );

  const chartData = useMemo(
    () =>
      (stats?.funnels ?? []).map((f) => ({
        name: formatFunnelLabel(f.funnel),
        dofollow: f.dofollow,
        nofollow: f.nofollow,
        canonical: f.canonical,
        pending: f.pending_approval + f.needs_human_action + f.submitted,
      })),
    [stats]
  );

  if (loading && !stats) {
    return <LoadingState text="Loading link building channels..." />;
  }

  const totals = stats?.totals;
  const bQuota = stats?.browser_quota;

  const funnelHeaderActions = (
    <HStack gap={2} align="center" wrap="wrap">
      {onOpenLiveBrowser && (totals?.needs_human_action ?? 0) > 0 && (
        <Button
          variant="secondary"
          size="sm"
          icon={<Icon icon={Monitor} size="sm" />}
          label={`Open Guided Browser (${totals?.needs_human_action})`}
          onClick={() => onOpenLiveBrowser("", undefined, { mode: "load_human_queue" })}
        />
      )}
      <Button
        variant="primary"
        size="sm"
        icon={<Icon icon={Compass} size="sm" />}
        label="Find New Sites"
        onClick={() => setShowDiscover(true)}
      />
      <MoreMenu
        label="More link building actions"
        variant="secondary"
        size="sm"
        items={[
          {
            id: "run-automation",
            label: automating ? "Running Automation..." : "Run Ready Tasks Automatically",
            icon: <Icon icon={Zap} size="sm" />,
            isDisabled: automating,
            onClick: () => void handleRunAutomation(),
          },
          ...(onOpenLiveBrowser
            ? [
                {
                  id: "open-live-browser",
                  label: "Open Guided Live Browser",
                  icon: <Icon icon={Monitor} size="sm" />,
                  onClick: () => onOpenLiveBrowser(""),
                },
              ]
            : []),
          {
            id: "retry-failed",
            label: retrying
              ? "Retrying..."
              : `Retry Unfinished Tasks${(totals?.failed ?? 0) > 0 ? ` (${totals?.failed})` : ""}`,
            icon: <Icon icon={RotateCcw} size="sm" />,
            isDisabled: retrying,
            onClick: () => void handleRetryFailed(),
          },
          {
            id: "refresh-payloads",
            label: refreshingPayloads ? "Updating Forms..." : "Refresh Prepared Form Details",
            icon: <Icon icon={RefreshCw} size="sm" />,
            isDisabled: refreshingPayloads,
            onClick: () => void handleRefreshOldPayloads(),
          },
          {
            id: "inspect-url",
            label: "Inspect a Site with AI",
            icon: <Icon icon={Globe} size="sm" />,
            onClick: () => setShowBrowse(true),
          },
          ...(onNavigate
            ? [
                {
                  id: "brand-kit",
                  label: "Edit Company Profile & Links",
                  icon: <Icon icon={Settings} size="sm" />,
                  onClick: () => onNavigate("settings?tile=brand-kit"),
                },
              ]
            : []),
          {
            id: "refresh-list",
            label: "Refresh Data",
            icon: <Icon icon={RefreshCw} size="sm" />,
            onClick: () => void load(),
          },
        ]}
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
                <Heading level={1}>Link Building &amp; Profiles</Heading>
                <Text type="supporting" color="secondary">
                  Find websites, review prepared submissions, handle guided logins, and track live links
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
            {/* Top Summary Strip */}
            <Grid columns={{ minWidth: 210, max: 4 }} gap={3}>
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Live Verified Links
                  </Text>
                  <Text type="display-2" weight="bold" color="primary" hasTabularNumbers>
                    {totals?.verified_live ?? 0}
                  </Text>
                  <Text type="supporting" color="secondary" hasTabularNumbers>
                    Standard {totals?.dofollow ?? 0} · Tagged {totals?.nofollow ?? 0} · Canonical {totals?.canonical ?? 0}
                  </Text>
                </VStack>
              </Card>

              <ClickableCard
                label="Filter tasks waiting for approval"
                padding={4}
                elevation="low"
                onClick={() => viewOpts.setActivePreset("pending_approval")}
              >
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Waiting for Approval
                  </Text>
                  <Text type="display-2" weight="bold" color="accent" hasTabularNumbers>
                    {totals?.pending_approval ?? 0}
                  </Text>
                  <Text type="supporting" color="secondary">
                    Click to review and approve
                  </Text>
                </VStack>
              </ClickableCard>

              <ClickableCard
                label="Filter tasks needing your help"
                padding={4}
                elevation="low"
                onClick={() => viewOpts.setActivePreset("needs_human")}
              >
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Needs Your Help
                  </Text>
                  <Text type="display-2" weight="bold" color="accent" hasTabularNumbers>
                    {totals?.needs_human_action ?? 0}
                  </Text>
                  <Text type="supporting" color="secondary">
                    Sign-ins or security checks to finish
                  </Text>
                </VStack>
              </ClickableCard>

              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Browser Automation
                  </Text>
                  <Text type="display-2" weight="bold" color="primary" hasTabularNumbers>
                    {bQuota?.unlimited
                      ? `Unlimited (${bQuota.used ?? 0} today)`
                      : `${bQuota?.used ?? 0} / ${bQuota?.daily_limit ?? 0}`}
                  </Text>
                  <HStack gap={1.5} align="center" wrap="wrap">
                    <StatusDot
                      variant={bQuota?.enabled ? "success" : "error"}
                      label={bQuota?.enabled ? "Browser automation active" : "Browser automation paused"}
                    />
                    <Text type="supporting" color="secondary" hasTabularNumbers>
                      {!bQuota?.enabled
                        ? "Paused"
                        : bQuota.unlimited
                          ? "Active"
                          : "Active today"}{" "}
                      · ${(totals?.cost_usd ?? 0).toFixed(4)}
                    </Text>
                    {!bQuota?.enabled && (
                      <Button
                        variant="secondary"
                        size="sm"
                        label="Turn On"
                        onClick={() => void handleEnableBrowserAutomation()}
                      />
                    )}
                  </HStack>
                </VStack>
              </Card>
            </Grid>

            {/* Channel Overview Matrix & Chart (flat top-level surface — no Card-in-Card) */}
            <VStack gap={3}>
              <HStack justify="between" align="center" wrap="wrap" gap={2}>
                <VStack gap={0.5}>
                  <Heading level={3}>Link Channels Overview</Heading>
                  <Text type="supporting" color="secondary">
                    Directories, profiles, GitHub lists, articles, and outreach across 11 channels
                  </Text>
                </VStack>
                <SegmentedControl
                  label="Channel view"
                  size="sm"
                  value={matrixMode}
                  onChange={(val) => setMatrixMode(val as "cards" | "compact")}
                >
                  <SegmentedControlItem value="cards" label="Cards" />
                  <SegmentedControlItem value="compact" label="Chart" />
                </SegmentedControl>
              </HStack>

              {matrixMode === "cards" ? (
                <Grid columns={{ minWidth: 210, max: 5 }} gap={3}>
                  {(stats?.funnels ?? []).map((fn: BacklinkFunnelSummary) => (
                    <Card key={fn.funnel} padding={3} elevation="low">
                      <VStack gap={2}>
                        <HStack justify="between" align="center">
                          <Text type="supporting" color="secondary">
                            Stage {fn.phase}
                          </Text>
                          <Text type="supporting" color="secondary" hasTabularNumbers>
                            {fn.used_today} today
                          </Text>
                        </HStack>
                        <Text type="label">{formatFunnelLabel(fn.funnel)}</Text>
                        <Text type="supporting" color="secondary" hasTabularNumbers>
                          {fn.total} total · {fn.verified_live} live
                          {fn.needs_human_action > 0 ? ` · ${fn.needs_human_action} need help` : ""}
                        </Text>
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
                              label="Find Sites"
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
                </Grid>
              ) : (
                <Card padding={4} elevation="low">
                  <ResponsiveContainer width="100%" height={260}>
                    <BarChart data={chartData} layout="vertical" margin={{ left: 24, right: 16 }}>
                      <CartesianGrid strokeDasharray="3 3" opacity={0.18} />
                      <XAxis type="number" allowDecimals={false} />
                      <YAxis dataKey="name" type="category" width={170} tick={{ fontSize: 11 }} />
                      <Tooltip />
                      <Bar
                        dataKey="dofollow"
                        name="Standard link"
                        stackId="a"
                        fill="var(--color-data-categorical-green)"
                      />
                      <Bar
                        dataKey="nofollow"
                        name="Tagged link"
                        stackId="a"
                        fill="var(--color-data-categorical-blue)"
                      />
                      <Bar
                        dataKey="canonical"
                        name="Canonical link"
                        stackId="a"
                        fill="var(--color-data-categorical-purple)"
                      />
                      <Bar
                        dataKey="pending"
                        name="In progress"
                        stackId="a"
                        fill="var(--color-data-categorical-orange)"
                      />
                    </BarChart>
                  </ResponsiveContainer>
                </Card>
              )}
            </VStack>

            {/* Task Queue */}
            <Card padding={5} elevation="low">
              <VStack gap={3}>
                <HStack justify="between" align="center" wrap="wrap" gap={2}>
                  <VStack gap={1}>
                    <Heading level={3}>Link Building Queue ({displayedActions.length})</Heading>
                    <SegmentedControl
                      label="Queue filter"
                      size="sm"
                      value={viewOpts.options.activePreset || "all"}
                      onChange={(val) => viewOpts.setActivePreset(val === "all" ? null : val)}
                    >
                      <SegmentedControlItem value="all" label={`All (${actions.length})`} />
                      <SegmentedControlItem value="auto_ready" label={`Auto-Ready (${autoReadyCount})`} />
                      <SegmentedControlItem value="human_queue" label={`Needs Review (${humanQueueCount})`} />
                      <SegmentedControlItem value="needs_human" label={`Needs Help (${needsHumanCount})`} />
                      <SegmentedControlItem value="ip_suspected" label={`Blocked (${ipSuspectedCount})`} />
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
                            <Heading level={4}>Inspection Output</Heading>
                            <ScrollableArea axis="both" height={240} label="Inspection output">
                              <Text type="code" textWrap="wrap" className="whitespace-pre-wrap">
                                {JSON.stringify(browseResult, null, 2)}
                              </Text>
                            </ScrollableArea>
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

          {/* Task Details Drawer */}
          <Sheet
            open={selectedAction !== null}
            onOpenChange={(open) => {
              if (!open) setSelectedAction(null);
            }}
            title={
              selectedAction
                ? selectedAction.target_domain
                : "Link Task"
            }
            subtitle={selectedAction?.target_url}
            widthClass="sm:max-w-4xl"
          >
            {selectedAction && (
              <VStack gap={4}>
                <HStack justify="between" align="center" wrap="wrap" gap={2}>
                  <HStack gap={1.5} align="center" wrap="wrap">
                    <Badge variant="info" label={formatFunnelLabel(selectedAction.funnel)} />
                    <StatusBadge value={selectedAction.status} />
                    {selectedAction.domain_auth_state && (
                      <StatusBadge value={selectedAction.domain_auth_state} />
                    )}
                    {selectedAction.domain_session?.has_storage_state && (
                      <Badge
                        variant="success"
                        label="Saved login session"
                      />
                    )}
                  </HStack>
                  <HStack gap={1.5} align="center" wrap="wrap">
                    {selectedAction.status === "needs_human_action" && onOpenLiveBrowser && (
                      <Button
                        variant="primary"
                        size="sm"
                        icon={<Icon icon={Monitor} size="sm" />}
                        label="Open Guided Browser"
                        onClick={() => {
                          const target =
                            selectedAction.last_paused_url || selectedAction.target_url;
                          const aid = selectedAction.id;
                          setSelectedAction(null);
                          onOpenLiveBrowser(target, aid);
                        }}
                      />
                    )}
                    {(selectedAction.status === "pending_approval" ||
                      selectedAction.status === "discovered") && (
                      <Button
                        variant="primary"
                        size="sm"
                        isLoading={busyId === selectedAction.id}
                        icon={<Icon icon={Sparkles} size="sm" />}
                        label="Approve & Queue"
                        onClick={() => void handleApprove(selectedAction, true)}
                      />
                    )}
                    {(selectedAction.status === "approved" ||
                      selectedAction.status === "failed") && (
                      <Button
                        variant="primary"
                        size="sm"
                        isLoading={busyId === selectedAction.id}
                        icon={<Icon icon={Play} size="sm" />}
                        label={selectedAction.status === "failed" ? "Try Again" : "Run Now"}
                        onClick={() => void handleExecuteNow(selectedAction)}
                      />
                    )}
                    <MoreMenu
                      label="More task actions"
                      variant="secondary"
                      size="sm"
                      items={[
                        {
                          id: "verify-live",
                          label: "Check Live Link Now",
                          icon: <Icon icon={ShieldCheck} size="sm" />,
                          isDisabled: busyId === selectedAction.id,
                          onClick: () => void handleVerifyLive(selectedAction),
                        },
                        ...(selectedAction.action_type === "browser_form" ||
                        selectedAction.action_type === "directory_submit" ||
                        selectedAction.action_type === "profile_create"
                          ? [
                              {
                                id: "dry-run",
                                label: "Preview Form (No Submit)",
                                icon: <Icon icon={Camera} size="sm" />,
                                isDisabled: busyId === selectedAction.id,
                                onClick: () => void handlePreviewBrowser(selectedAction),
                              },
                            ]
                          : []),
                        ...(selectedAction.domain_id && onNavigate
                          ? [
                              {
                                id: "open-workspace",
                                label: "Open Website Workspace",
                                icon: <Icon icon={ExternalLink} size="sm" />,
                                onClick: () => onNavigate(`domains/${selectedAction.domain_id}`),
                              },
                            ]
                          : []),
                        ...(selectedAction.domain_id &&
                        selectedAction.domain_auth_state !== "logged_in"
                          ? [
                              {
                                id: "mark-logged-in",
                                label: `Mark Website Signed In (${formatAuthStateLabel(selectedAction.domain_auth_state)})`,
                                icon: <Icon icon={CheckCircle2} size="sm" />,
                                isDisabled: busyId === selectedAction.id,
                                onClick: () => void handleMarkLoggedIn(selectedAction),
                              },
                            ]
                          : []),
                        {
                          id: "start-over",
                          label: "Start Task Over",
                          icon: <Icon icon={RotateCcw} size="sm" />,
                          isDisabled: busyId === selectedAction.id,
                          onClick: () => void handleStartOver(selectedAction, false),
                        },
                        ...(selectedAction.domain_session?.has_storage_state ||
                        selectedAction.domain_session?.has_portal_creds
                          ? [
                              {
                                id: "start-over-clear",
                                label: "Start Over & Clear Saved Login",
                                icon: <Icon icon={RotateCcw} size="sm" />,
                                isDisabled: busyId === selectedAction.id,
                                onClick: () => void handleStartOver(selectedAction, true),
                              },
                            ]
                          : []),
                        ...(selectedAction.status === "pending_approval" ||
                        selectedAction.status === "discovered"
                          ? [
                              {
                                id: "reject",
                                label: "Skip This Task",
                                variant: "destructive" as const,
                                icon: <Icon icon={X} size="sm" />,
                                isDisabled: busyId === selectedAction.id,
                                onClick: () => void handleReject(selectedAction),
                              },
                            ]
                          : []),
                        ...(selectedAction.domain_auth_state !== "blocked"
                          ? [
                              {
                                id: "omit-site",
                                label: "Block & Ignore Website",
                                variant: "destructive" as const,
                                icon: <Icon icon={Ban} size="sm" />,
                                isDisabled: busyId === selectedAction.id,
                                onClick: () =>
                                  void handleOmitActionDomain(selectedAction, "ip_blocked"),
                              },
                            ]
                          : []),
                      ]}
                    />
                  </HStack>
                </HStack>

                <TabList
                  value={drawerTab}
                  onChange={(val) =>
                    setDrawerTab(val as "payload" | "proof" | "handoff" | "timeline")
                  }
                  hasDivider
                >
                  <Tab value="payload" label="Prepared Info" />
                  <Tab value="handoff" label="Guided Help" />
                  <Tab value="proof" label="Screenshots & Check" />
                  <Tab value="timeline" label="Activity Log" />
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
                          <Heading level={4}>Latest Screenshot</Heading>
                          <Button
                            variant="secondary"
                            size="sm"
                            label="Full Size"
                            onClick={() => setShowLightbox(true)}
                          />
                        </HStack>
                        <ClickableCard
                          label="View full size screenshot"
                          padding={1}
                          onClick={() => setShowLightbox(true)}
                        >
                          <AspectRatio ratio={16 / 10} fit="contain">
                            <img
                              src={screenshotBlobUrl}
                              alt={`Screenshot for task on ${selectedAction.target_domain}`}
                            />
                          </AspectRatio>
                        </ClickableCard>
                      </VStack>
                    ) : (
                      <EmptyState
                        title="No screenshot captured yet"
                        description='Choose "Preview Form (No Submit)" from the menu above or run the task to capture a screenshot.'
                        isCompact
                      />
                    )}

                    <Section variant="muted" padding={3}>
                      <VStack gap={2}>
                        <HStack justify="between" align="center">
                          <HStack gap={1.5} align="center">
                            <Icon icon={Bot} size="sm" color="secondary" />
                            <Heading level={4}>Automated Check Summary</Heading>
                          </HStack>
                          <Text type="supporting" color="secondary" hasTabularNumbers>
                            {selectedAction.steps_taken} steps · ${selectedAction.cost_usd.toFixed(4)}
                          </Text>
                        </HStack>

                        {selectedAction.judgement ? (
                          <VStack gap={1.5}>
                            <HStack gap={1.5} wrap="wrap">
                              <Badge
                                variant={selectedAction.judgement.success ? "success" : "warning"}
                                label={selectedAction.judgement.success ? "Completed" : "Needs review"}
                              />
                              {selectedAction.judgement.captcha && (
                                <Badge variant="warning" label="Security check flagged" />
                              )}
                              {selectedAction.judgement.prompt_injection && (
                                <Badge variant="error" label="Unsafe page text flagged" />
                              )}
                            </HStack>
                            {selectedAction.judgement.failure_reason && (
                              <Text type="supporting" color="secondary">
                                What happened: {selectedAction.judgement.failure_reason}
                              </Text>
                            )}
                            {selectedAction.judgement.gotchas && (
                              <Collapsible
                                trigger={<Text type="label">Technical notes from browser run</Text>}
                                defaultIsOpen={false}
                              >
                                <Text type="code" textWrap="wrap" className="whitespace-pre-wrap">
                                  {Array.isArray(selectedAction.judgement.gotchas)
                                    ? selectedAction.judgement.gotchas.join("\n")
                                    : String(selectedAction.judgement.gotchas)}
                                </Text>
                              </Collapsible>
                            )}
                          </VStack>
                        ) : (
                          <Text type="supporting" color="secondary">
                            No automated check summary recorded yet.
                          </Text>
                        )}
                      </VStack>
                    </Section>
                  </VStack>
                )}

                {drawerTab === "handoff" && (
                  <HumanActionGuide
                    mode="drawer"
                    action={selectedAction}
                    session={selectedAction.domain_session ?? null}
                    browserEnabled={Boolean(stats?.browser_quota?.enabled ?? true)}
                    interactiveHandoffAvailable={
                      selectedAction.interactive_handoff_available ??
                      stats?.browser_quota?.interactive_handoff_available ??
                      false
                    }
                    interactiveHandoffActive={Boolean(selectedAction.interactive_handoff_active)}
                    busy={busyId === selectedAction.id}
                    onNotify={onNotify}
                    onOpenLiveBrowser={
                      onOpenLiveBrowser
                        ? (url, actionId) => {
                            setSelectedAction(null);
                            onOpenLiveBrowser(url, actionId);
                          }
                        : undefined
                    }
                    onResumeAutomation={() => handleResumeAction(selectedAction)}
                    onStartInteractiveChrome={() => handleStartHandoffBrowser(selectedAction)}
                    onCompleteInteractiveChrome={() => handleCompleteHandoffBrowser(selectedAction)}
                    onSubmitManualResult={handleSubmitManualResult}
                    onOmitSite={(reason) => handleOmitActionDomain(selectedAction, reason)}
                    onOpenVaultModal={onNavigate ? () => onNavigate("vault") : undefined}
                    onClearDomainSession={(domain) => handleClearDomainSession(domain)}
                  />
                )}

                {drawerTab === "timeline" && (
                  <VStack gap={2}>
                    {(selectedAction.execution_log ?? []).map((entry, idx) => (
                      <Section key={idx} variant="muted" padding={2}>
                        <VStack gap={1}>
                          <HStack justify="between">
                            <Text type="label">{String(entry.event ?? "Update").replace(/_/g, " ")}</Text>
                            <Text type="supporting" color="secondary" hasTabularNumbers>
                              {formatTime(String(entry.ts ?? ""))}
                            </Text>
                          </HStack>
                          <Collapsible
                            trigger={<Text type="supporting" color="secondary">Technical log entry</Text>}
                            defaultIsOpen={false}
                          >
                            <Text type="code" color="secondary" textWrap="wrap" className="whitespace-pre-wrap">
                              {JSON.stringify(entry, null, 2)}
                            </Text>
                          </Collapsible>
                        </VStack>
                      </Section>
                    ))}
                    {(!selectedAction.execution_log || selectedAction.execution_log.length === 0) && (
                      <EmptyState title="No activity logged yet" isCompact />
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
                  title={`Screenshot · ${selectedAction?.target_domain ?? ""}`}
                  onOpenChange={setShowLightbox}
                  hasDivider
                />
              }
              content={
                <LayoutContent padding={4}>
                  {screenshotBlobUrl && (
                    <AspectRatio ratio={16 / 10} fit="contain">
                      <img
                        src={screenshotBlobUrl}
                        alt="Full size screenshot"
                      />
                    </AspectRatio>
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
