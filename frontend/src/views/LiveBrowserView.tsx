import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import RFB from "@novnc/novnc";
import {
  ArrowLeft,
  ArrowRight,
  Ban,
  Bot,
  Check,
  ClipboardCopy,
  Globe,
  Hand,
  KeyRound,
  Monitor,
  PanelRightClose,
  PanelRightOpen,
  Play,
  Plus,
  RefreshCw,
  RotateCw,
  ShieldCheck,
  Sparkles,
  Trash2,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  SharedBrowserContext,
  SharedBrowserStatus,
} from "../api/client";
import { LoadingState, StatusBadge } from "../components/ui";

export interface LiveBrowserIntent {
  url?: string;
  actionId?: number;
  autoTakeControl?: boolean;
  mode?: "load_human_queue";
  includeFailed?: boolean;
}

function mouseButtonName(button: number): string {
  if (button === 1) return "middle";
  if (button === 2) return "right";
  return "left";
}

export function LiveBrowserView({
  onNotify,
  onNavigate,
  initialIntent,
  onClearInitialIntent,
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  initialIntent?: LiveBrowserIntent | null;
  onClearInitialIntent?: () => void;
  embedded?: boolean;
}) {
  const [status, setStatus] = useState<SharedBrowserStatus | null>(null);
  const [context, setContext] = useState<SharedBrowserContext | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [addressInput, setAddressInput] = useState("");
  const [showSidecar, setShowSidecar] = useState(true);
  const [streamConnected, setStreamConnected] = useState(false);
  const [pasteDraft, setPasteDraft] = useState("");

  // Save-to-Vault modal
  const [showVaultModal, setShowVaultModal] = useState(false);
  const [vaultPlatform, setVaultPlatform] = useState("");
  const [vaultEmail, setVaultEmail] = useState("");
  const [vaultProfileUrl, setVaultProfileUrl] = useState("");
  const [vaultUsername, setVaultUsername] = useState("");
  const [vaultPassword, setVaultPassword] = useState("");
  const [savingVault, setSavingVault] = useState(false);

  // Hand-off to bot selector & multi-tab verification queue
  const [handoffActionId, setHandoffActionId] = useState<string>("");
  const [includeFailedInQueue, setIncludeFailedInQueue] = useState(false);

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const novncContainerRef = useRef<HTMLDivElement | null>(null);
  const cdpWsRef = useRef<WebSocket | null>(null);
  const rfbRef = useRef<RFB | null>(null);
  const lastControlModeRef = useRef<boolean | null>(null);
  const lastActiveTabIdRef = useRef<string>("");

  const leaseState = status?.lease?.lease_state ?? "idle";
  const isHumanControl = leaseState === "human_control";
  const isBotControl = leaseState === "bot_control";
  const activeUrl = status?.active_tab?.url || status?.lease?.current_url || "";
  const activeTabId = status?.active_tab?.id ?? "";

  const tabBindings = useMemo(() => status?.tab_bindings ?? {}, [status?.tab_bindings]);
  const bindingList = useMemo(() => {
    const tabOrder = new Map((status?.tabs ?? []).map((t, idx) => [t.id, idx]));
    return Object.values(tabBindings).sort(
      (a, b) => (tabOrder.get(a.tab_id) ?? 999) - (tabOrder.get(b.tab_id) ?? 999)
    );
  }, [tabBindings, status?.tabs]);
  const activeBinding = activeTabId ? tabBindings[activeTabId] : undefined;
  const awaitingBindings = useMemo(
    () => bindingList.filter((b) => b.queue_state === "awaiting_human"),
    [bindingList]
  );
  const enqueuedBindings = useMemo(
    () => bindingList.filter((b) => b.queue_state === "enqueued"),
    [bindingList]
  );

  const loadStatus = useCallback(async () => {
    try {
      const next = await api.getBrowserStatus();
      setStatus(next);
      const nextTabId = next.active_tab?.id || "";
      const tabUrl = next.active_tab?.url || next.lease.current_url || "";
      const tabChanged = Boolean(nextTabId && nextTabId !== lastActiveTabIdRef.current);
      if (nextTabId) {
        lastActiveTabIdRef.current = nextTabId;
      }
      if (tabUrl && tabUrl !== "about:blank") {
        setAddressInput((prev) => (tabChanged || !prev ? tabUrl : prev));
      }
      const ctx = await api
        .getBrowserContext(tabUrl || undefined, nextTabId || undefined)
        .catch(() => null);
      if (ctx) {
        setContext(ctx);
        const tabBinding = nextTabId ? next.tab_bindings?.[nextTabId] : undefined;
        const primaryActionId = ctx.bound_action?.id ?? tabBinding?.action_id;
        if (primaryActionId) {
          setHandoffActionId(String(primaryActionId));
        } else if (ctx.actions.length > 0) {
          setHandoffActionId((prev) =>
            prev && ctx.actions.some((a) => String(a.id) === prev)
              ? prev
              : String(ctx.actions[0].id)
          );
        } else {
          setHandoffActionId("");
        }
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load shared browser status", "error");
    } finally {
      setLoading(false);
    }
  }, [onNotify]);

  useEffect(() => {
    void loadStatus();
    const timer = window.setInterval(() => void loadStatus(), 4000);
    return () => window.clearInterval(timer);
  }, [loadStatus]);

  // Apply external intent ("Open in Live Browser" / "Load Needs-Human Tabs" from BacklinkFunnels)
  useEffect(() => {
    if (!initialIntent) return;
    const intent = initialIntent;
    onClearInitialIntent?.();
    if (intent.mode === "load_human_queue") {
      const incFailed = Boolean(intent.includeFailed);
      setIncludeFailedInQueue(incFailed);
      setBusy(true);
      api
        .loadHumanBrowserQueue({
          statuses: incFailed ? ["needs_human_action", "failed"] : ["needs_human_action"],
          action_ids: intent.actionId ? [intent.actionId] : undefined,
        })
        .then((res) => {
          setStatus(res.status);
          if (res.status.active_tab?.id) {
            lastActiveTabIdRef.current = res.status.active_tab.id;
          }
          if (res.status.active_tab?.url && res.status.active_tab.url !== "about:blank") {
            setAddressInput(res.status.active_tab.url);
          }
          onNotify(
            res.loaded_count > 0
              ? `Loaded ${res.loaded_count} verification tab(s) into Live Browser`
              : "No matching needs-human tasks found to load"
          );
          void loadStatus();
        })
        .catch((err) => {
          onNotify(
            err instanceof Error ? err.message : "Failed to load verification tabs",
            "error"
          );
        })
        .finally(() => setBusy(false));
      return;
    }
    if (intent.url) {
      setAddressInput(intent.url);
    }
    if (intent.actionId) {
      setHandoffActionId(String(intent.actionId));
    }
    if (intent.autoTakeControl !== false) {
      setBusy(true);
      api
        .takeBrowserControl({
          url: intent.url || undefined,
          action_id: intent.actionId,
        })
        .then((next) => {
          setStatus(next);
          if (next.active_tab?.id) {
            lastActiveTabIdRef.current = next.active_tab.id;
          }
          const resolvedUrl = next.active_tab?.url || next.lease.current_url || intent.url;
          if (resolvedUrl && resolvedUrl !== "about:blank") {
            setAddressInput(resolvedUrl);
          }
          onNotify("Live Browser control claimed");
          void loadStatus();
        })
        .catch((err) => {
          onNotify(err instanceof Error ? err.message : "Failed to claim control", "error");
        })
        .finally(() => setBusy(false));
    }
  }, [initialIntent, onClearInitialIntent, onNotify, loadStatus]);

  // Reconnect WS stream whenever enabled/mode/running changes OR lease_state crosses human_control <-> observer
  const controlBool = isHumanControl;
  const browserEnabled = Boolean(status?.enabled);
  const browserMode = status?.mode ?? "cdp_screencast";
  const browserRunning = Boolean(status?.running);

  useEffect(() => {
    if (!browserEnabled || !browserRunning) {
      setStreamConnected(false);
      return;
    }

    let cancelled = false;
    lastControlModeRef.current = controlBool;

    const cleanup = () => {
      if (rfbRef.current) {
        try {
          rfbRef.current.disconnect();
        } catch {
          // ignore
        }
        rfbRef.current = null;
      }
      if (cdpWsRef.current) {
        try {
          cdpWsRef.current.close();
        } catch {
          // ignore
        }
        cdpWsRef.current = null;
      }
      setStreamConnected(false);
    };

    const connect = async () => {
      cleanup();
      try {
        const { ticket } = await api.issueWsTicket();
        if (cancelled) return;
        const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
        const wsUrl = `${proto}//${window.location.host}/ws/browser/live?ticket=${encodeURIComponent(ticket)}`;

        if (browserMode === "novnc_proxy") {
          const container = novncContainerRef.current;
          if (!container) return;
          container.innerHTML = "";
          const rfb = new RFB(container, wsUrl, { shared: true, wsProtocols: ["binary"] });
          rfb.viewOnly = !controlBool;
          rfb.scaleViewport = true;
          rfb.resizeSession = false;
          rfb.focusOnClick = true;
          rfb.addEventListener("connect", () => {
            if (!cancelled) setStreamConnected(true);
          });
          rfb.addEventListener("disconnect", () => {
            if (!cancelled) setStreamConnected(false);
          });
          rfbRef.current = rfb;
          return;
        }

        const ws = new WebSocket(wsUrl);
        cdpWsRef.current = ws;
        ws.onopen = () => {
          if (!cancelled) setStreamConnected(true);
        };
        ws.onclose = () => {
          if (!cancelled) setStreamConnected(false);
        };
        ws.onmessage = (ev) => {
          if (cancelled || typeof ev.data !== "string") return;
          try {
            const payload = JSON.parse(ev.data) as {
              type?: string;
              data?: string;
            };
            if (payload.type === "frame" && payload.data && canvasRef.current) {
              const img = new Image();
              img.onload = () => {
                const canvas = canvasRef.current;
                if (!canvas) return;
                const ctx = canvas.getContext("2d");
                if (!ctx) return;
                if (canvas.width !== img.naturalWidth || canvas.height !== img.naturalHeight) {
                  canvas.width = img.naturalWidth || 1440;
                  canvas.height = img.naturalHeight || 900;
                }
                ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
              };
              img.src = `data:image/jpeg;base64,${payload.data}`;
            }
          } catch {
            // ignore malformed frame
          }
        };
      } catch {
        if (!cancelled) setStreamConnected(false);
      }
    };

    void connect();
    return () => {
      cancelled = true;
      cleanup();
    };
  }, [browserEnabled, browserMode, browserRunning, controlBool, activeTabId]);

  const handleTakeControl = async () => {
    setBusy(true);
    try {
      const activeBinding = activeTabId ? tabBindings[activeTabId] : undefined;
      const parsedActionId =
        activeBinding?.action_id ?? (handoffActionId ? Number(handoffActionId) : undefined);
      const next = await api.takeBrowserControl({
        tab_id: activeTabId ?? undefined,
        action_id:
          parsedActionId !== undefined && Number.isFinite(parsedActionId)
            ? parsedActionId
            : undefined,
      });
      setStatus(next);
      if (next.active_tab?.id) {
        lastActiveTabIdRef.current = next.active_tab.id;
      }
      const resolvedUrl = next.active_tab?.url || next.lease.current_url || "";
      if (resolvedUrl && resolvedUrl !== "about:blank") {
        setAddressInput(resolvedUrl);
      }
      onNotify(
        isBotControl
          ? "Paused bot and took over Live Browser"
          : "You now control the persistent Live Browser"
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Take control failed", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleRelease = async (withHandoffActionId?: number) => {
    setBusy(true);
    try {
      const next = await api.releaseBrowserControl({
        save_domain_session: true,
        handoff_action_id: withHandoffActionId,
      });
      setStatus(next);
      onNotify(
        withHandoffActionId
          ? `Handed off to bot for Action #${withHandoffActionId}`
          : enqueuedBindings.length > 0
          ? `Released browser control — agent worker taking over ${enqueuedBindings.length} queued tab(s)`
          : "Released browser control and saved session cookies"
      );
      void loadStatus();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Release failed", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleLoadHumanQueue = async (includeFailedOverride?: boolean) => {
    const useFailed = includeFailedOverride ?? includeFailedInQueue;
    setBusy(true);
    try {
      const res = await api.loadHumanBrowserQueue({
        statuses: useFailed ? ["needs_human_action", "failed"] : ["needs_human_action"],
      });
      setStatus(res.status);
      if (res.status.active_tab?.id) {
        lastActiveTabIdRef.current = res.status.active_tab.id;
      }
      const nextUrl = res.status.active_tab?.url || res.status.lease.current_url || "";
      if (nextUrl && nextUrl !== "about:blank") {
        setAddressInput(nextUrl);
      }
      const ctx = await api
        .getBrowserContext(nextUrl || undefined, res.status.active_tab?.id || undefined)
        .catch(() => null);
      if (ctx) setContext(ctx);
      onNotify(
        res.loaded_count > 0
          ? `Loaded ${res.loaded_count} verification tab(s) — verify each tab and click Mark Done & Enqueue`
          : "No matching needs-human tasks found"
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load verification tabs", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleCompleteTabHandoff = async (targetTabId?: string, actionIdOverride?: number) => {
    const tabIdToComplete = targetTabId || activeTabId;
    if (!tabIdToComplete) {
      onNotify("No active tab selected to mark done", "error");
      return;
    }
    const binding = tabBindings[tabIdToComplete];
    const chosenActionId =
      actionIdOverride ??
      binding?.action_id ??
      (handoffActionId ? Number(handoffActionId) : undefined);
    setBusy(true);
    try {
      const res = await api.completeBrowserTabHandoff(tabIdToComplete, {
        action_id: chosenActionId,
        save_domain_session: true,
        enqueue_execution: true,
        auto_advance: true,
        release_if_queue_empty: false,
      });
      setStatus(res.status);
      if (res.status.active_tab?.id) {
        lastActiveTabIdRef.current = res.status.active_tab.id;
      }
      const nextUrl = res.status.active_tab?.url || res.status.lease.current_url || "";
      if (nextUrl && nextUrl !== "about:blank") {
        setAddressInput(nextUrl);
      }
      const ctx = await api
        .getBrowserContext(nextUrl || undefined, res.status.active_tab?.id || undefined)
        .catch(() => null);
      if (ctx) setContext(ctx);
      onNotify(
        res.remaining_count > 0
          ? `Action #${res.action.id} marked done & enqueued (${res.remaining_count} tab(s) remaining)`
          : `Action #${res.action.id} marked done & enqueued — click Finish & Start Agent Queue when ready`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to mark tab done", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleNav = async (
    action: "goto" | "back" | "forward" | "reload" | "new_tab" | "activate_tab" | "close_tab",
    opts?: { url?: string; tab_id?: string }
  ) => {
    setBusy(true);
    try {
      const res = await api.navigateBrowser({ action, ...opts });
      setStatus(res.status);
      if (res.status.active_tab?.id) {
        lastActiveTabIdRef.current = res.status.active_tab.id;
      }
      if (res.status.active_tab?.url && res.status.active_tab.url !== "about:blank") {
        setAddressInput(res.status.active_tab.url);
      }
      const ctx = await api
        .getBrowserContext(
          res.status.active_tab?.url || undefined,
          res.status.active_tab?.id || undefined
        )
        .catch(() => null);
      if (ctx) setContext(ctx);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Navigation failed", "error");
    } finally {
      setBusy(false);
    }
  };

  const handlePruneTabs = async () => {
    setBusy(true);
    try {
      const res = await api.pruneBrowserTabs();
      setStatus(res.status);
      const rec = res.reconciled as { closed_ids?: string[]; recycled_ids?: string[] };
      const closedCount = rec.closed_ids?.length ?? 0;
      const recycledCount = rec.recycled_ids?.length ?? 0;
      onNotify(
        `Pruned ${closedCount} idle/excess tab(s)${recycledCount > 0 ? `, recycled ${recycledCount} sentinel tab` : ""}`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to prune idle tabs", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleOmitActiveSite = async () => {
    const rawDomain = (context?.domain || activeUrl || "").trim();
    if (!rawDomain || rawDomain === "about:blank") {
      onNotify("No active domain loaded to omit", "error");
      return;
    }
    setBusy(true);
    try {
      const res = await api.omitDomainByName({
        domain_or_url: rawDomain,
        reason: "ip_blocked",
        notes: "Omitted from Live Browser Workspace",
      });
      onNotify(
        `Omitted ${res.domain.domain} (${res.rejected_actions} actions cancelled, ${res.closed_tabs.length} tab(s) closed)`
      );
      await loadStatus();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to omit active domain", "error");
    } finally {
      setBusy(false);
    }
  };

  const openVaultCaptureModal = () => {
    setVaultPlatform(context?.domain || "");
    setVaultEmail(context?.brand_kit?.support_email || "");
    setVaultProfileUrl(activeUrl || "");
    setVaultUsername(context?.session?.portal_username || "");
    setVaultPassword("");
    setShowVaultModal(true);
  };

  const handleSaveVault = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingVault(true);
    try {
      const res = await api.saveBrowserLoginToVault({
        platform_name: vaultPlatform.trim() || undefined,
        login_email: vaultEmail.trim() || undefined,
        profile_url: vaultProfileUrl.trim() || undefined,
        username: vaultUsername.trim() || undefined,
        password: vaultPassword || undefined,
        domain: context?.domain || undefined,
      });
      onNotify(`Saved verified login for ${String(res.target_domain || "domain")} to Vault`);
      setShowVaultModal(false);
      await loadStatus();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save login to Vault", "error");
    } finally {
      setSavingVault(false);
    }
  };

  const mapCanvasCoords = (e: React.MouseEvent<HTMLCanvasElement>): { x: number; y: number } => {
    const canvas = canvasRef.current;
    if (!canvas) return { x: 0, y: 0 };
    const rect = canvas.getBoundingClientRect();
    const scaleX = (canvas.width || 1440) / Math.max(1, rect.width);
    const scaleY = (canvas.height || 900) / Math.max(1, rect.height);
    return {
      x: Math.round((e.clientX - rect.left) * scaleX),
      y: Math.round((e.clientY - rect.top) * scaleY),
    };
  };

  const sendCdpInput = (payload: Record<string, unknown>) => {
    if (!isHumanControl || !cdpWsRef.current || cdpWsRef.current.readyState !== WebSocket.OPEN) {
      return;
    }
    cdpWsRef.current.send(JSON.stringify(payload));
  };

  const handleCanvasPaste = () => {
    if (!pasteDraft.trim()) return;
    if (browserMode === "novnc_proxy") {
      rfbRef.current?.clipboardPasteFrom(pasteDraft);
    } else {
      sendCdpInput({ type: "insertText", text: pasteDraft });
    }
    setPasteDraft("");
    onNotify("Sent text to browser");
  };

  const copyField = async (label: string, val?: string | null) => {
    if (!val) return;
    try {
      await navigator.clipboard.writeText(val);
      onNotify(`Copied ${label}`);
    } catch {
      onNotify(`Could not copy ${label}`, "error");
    }
  };

  const proxyBadge = useMemo(() => {
    const p = status?.proxy;
    if (!p) return { variant: "neutral" as const, label: "Proxy: Unknown" };
    if (!p.enabled) return { variant: "neutral" as const, label: "Direct IP (No Proxy)" };
    if (p.fail_closed && p.last_test_ok === false) {
      return { variant: "error" as const, label: `Proxy Offline (${p.label})` };
    }
    if (p.last_tested_ip) {
      return { variant: "success" as const, label: `Proxy: ${p.label} (${p.last_tested_ip})` };
    }
    return { variant: "info" as const, label: `Proxy: ${p.label} (${p.protocol})` };
  }, [status?.proxy]);

  if (loading && !status) {
    return <LoadingState text="Connecting to shared persistent browser..." />;
  }

  const browserActions = (
    <HStack gap={2} align="center" wrap="wrap">
      <Button
        variant="secondary"
        size="sm"
        icon={
          status?.proxy?.enabled ? (
            status.proxy.last_test_ok === false ? (
              <WifiOff className="w-3.5 h-3.5" />
            ) : (
              <Wifi className="w-3.5 h-3.5" />
            )
          ) : (
            <Globe className="w-3.5 h-3.5" />
          )
        }
        label={proxyBadge.label}
        onClick={() => onNavigate("settings?tile=browser")}
      />
      <Button
        variant="secondary"
        size="sm"
        icon={showSidecar ? <PanelRightClose className="w-3.5 h-3.5" /> : <PanelRightOpen className="w-3.5 h-3.5" />}
        label={showSidecar ? "Hide Brand Sidecar" : "Show Brand Sidecar"}
        onClick={() => setShowSidecar((v) => !v)}
      />
      <Button
        variant="secondary"
        size="sm"
        icon={<RefreshCw className="w-3.5 h-3.5" />}
        label="Refresh"
        onClick={() => void loadStatus()}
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
                <HStack gap={2} align="center" wrap="wrap">
                  <Heading level={1}>Live Browser Workspace</Heading>
                  <Badge
                    variant={
                      isHumanControl ? "success" : isBotControl ? "warning" : "neutral"
                    }
                    label={
                      isHumanControl
                        ? `You Are In Control${
                            status?.lease.remaining_seconds != null
                              ? ` (${Math.ceil(status.lease.remaining_seconds / 60)}m)`
                              : ""
                          }`
                        : isBotControl
                        ? `Bot Running Action #${status?.lease.action_id ?? "?"}`
                        : "Idle"
                    }
                  />
                  <Badge
                    variant={streamConnected ? "success" : "neutral"}
                    label={streamConnected ? `Stream Live (${browserMode})` : "Stream Disconnected"}
                  />
                  {status?.tab_budget && (
                    <Badge
                      variant={
                        status.tab_budget.bot_tabs_open >= status.tab_budget.max_bot_tabs ||
                        status.tab_budget.human_tabs_open >= status.tab_budget.max_human_tabs
                          ? "warning"
                          : "info"
                      }
                      label={`Tabs: Bot ${status.tab_budget.bot_tabs_open}/${status.tab_budget.max_bot_tabs} · Human ${status.tab_budget.human_tabs_open}/${status.tab_budget.max_human_tabs}`}
                    />
                  )}
                </HStack>
                <Text type="supporting" color="secondary">
                  Persistent authenticated Chromium shared between you and browser-use (no cold sessions)
                </Text>
              </VStack>
              {browserActions}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={4}>
            {embedded && (
              <HStack justify="between" align="center" gap={2} wrap="wrap">
                <HStack gap={2} align="center" wrap="wrap">
                  <Badge
                    variant={
                      isHumanControl ? "success" : isBotControl ? "warning" : "neutral"
                    }
                    label={
                      isHumanControl
                        ? `You Are In Control${
                            status?.lease.remaining_seconds != null
                              ? ` (${Math.ceil(status.lease.remaining_seconds / 60)}m)`
                              : ""
                          }`
                        : isBotControl
                        ? `Bot Running Action #${status?.lease.action_id ?? "?"}`
                        : "Idle"
                    }
                  />
                  <Badge
                    variant={streamConnected ? "success" : "neutral"}
                    label={streamConnected ? `Stream Live (${browserMode})` : "Stream Disconnected"}
                  />
                  {status?.tab_budget && (
                    <Badge
                      variant={
                        status.tab_budget.bot_tabs_open >= status.tab_budget.max_bot_tabs ||
                        status.tab_budget.human_tabs_open >= status.tab_budget.max_human_tabs
                          ? "warning"
                          : "info"
                      }
                      label={`Tabs: Bot ${status.tab_budget.bot_tabs_open}/${status.tab_budget.max_bot_tabs} · Human ${status.tab_budget.human_tabs_open}/${status.tab_budget.max_human_tabs}`}
                    />
                  )}
                </HStack>
                {browserActions}
              </HStack>
            )}
            {!status?.enabled && (
              <Banner
                status="warning"
                container="card"
                title="Shared Persistent Browser Is Disabled"
                description="Set OAS_SHARED_BROWSER_ENABLED=true in .env (and restart OAS) to boot the persistent server Chromium workspace."
              />
            )}

            {status?.enabled && !status.running && (
              <Banner
                status="info"
                container="card"
                title="Shared Browser Ready to Boot"
                description={
                  status.mode === "novnc_proxy"
                    ? "Waiting for oas-browser sidecar container on CDP port 9222."
                    : "Click 'Take Control' to launch local headed Chromium with your persistent profile."
                }
              />
            )}

            {/* Top Control Strip */}
            <Card padding={3} elevation="low">
              <VStack gap={3}>
                <HStack justify="between" align="center" wrap="wrap" gap={2}>
                  <HStack gap={1.5} align="center">
                    <Button
                      variant="secondary"
                      size="sm"
                      isIconOnly
                      isDisabled={!isHumanControl || busy}
                      label="Back"
                      icon={<ArrowLeft className="w-4 h-4" />}
                      onClick={() => void handleNav("back")}
                    />
                    <Button
                      variant="secondary"
                      size="sm"
                      isIconOnly
                      isDisabled={!isHumanControl || busy}
                      label="Forward"
                      icon={<ArrowRight className="w-4 h-4" />}
                      onClick={() => void handleNav("forward")}
                    />
                    <Button
                      variant="secondary"
                      size="sm"
                      isIconOnly
                      isDisabled={!isHumanControl || busy}
                      label="Reload"
                      icon={<RotateCw className="w-4 h-4" />}
                      onClick={() => void handleNav("reload")}
                    />
                  </HStack>

                  <form
                    style={{ flex: "1 1 320px", minWidth: 240 }}
                    onSubmit={(e) => {
                      e.preventDefault();
                      if (addressInput.trim()) {
                        void handleNav("goto", { url: addressInput.trim() });
                      }
                    }}
                  >
                    <HStack gap={2} align="center">
                      <div style={{ flex: 1 }}>
                        <TextInput
                          label="Browser URL"
                          isLabelHidden
                          type="url"
                          placeholder="https://example.com/submit"
                          isDisabled={!isHumanControl}
                          value={addressInput}
                          onChange={(val) => setAddressInput(val)}
                        />
                      </div>
                      <Button
                        type="submit"
                        variant="secondary"
                        size="sm"
                        isDisabled={!isHumanControl || busy || !addressInput.trim()}
                        label="Go"
                      />
                    </HStack>
                  </form>

                  <HStack gap={2} align="center" wrap="wrap">
                    <Button
                      variant="secondary"
                      size="sm"
                      isLoading={busy}
                      isDisabled={!status?.enabled}
                      icon={<Monitor className="w-3.5 h-3.5" />}
                      label={
                        bindingList.length > 0
                          ? `Sync Verification Tabs (${bindingList.length})`
                          : "Load Needs-Human Tabs"
                      }
                      onClick={() => void handleLoadHumanQueue()}
                    />
                    {!isHumanControl && (
                      <Button
                        variant={isBotControl ? "destructive" : "primary"}
                        size="sm"
                        isLoading={busy}
                        isDisabled={!status?.enabled}
                        icon={<Hand className="w-3.5 h-3.5" />}
                        label={isBotControl ? "Pause & Take Over" : "Take Control"}
                        onClick={() => void handleTakeControl()}
                      />
                    )}
                    {isHumanControl && (
                      <>
                        {(context?.domain || (activeUrl && activeUrl !== "about:blank")) && (
                          <Button
                            variant="destructive"
                            size="sm"
                            isDisabled={busy}
                            icon={<Ban className="w-3.5 h-3.5" />}
                            label="Omit Active Site"
                            onClick={() => void handleOmitActiveSite()}
                          />
                        )}
                        <Button
                          variant="secondary"
                          size="sm"
                          isLoading={busy}
                          icon={<Trash2 className="w-3.5 h-3.5" />}
                          label="Prune Idle Tabs"
                          onClick={() => void handlePruneTabs()}
                        />
                        {activeBinding && activeBinding.queue_state === "awaiting_human" && (
                          <Button
                            variant="primary"
                            size="sm"
                            isLoading={busy}
                            icon={<Check className="w-3.5 h-3.5" />}
                            label={`Mark #${activeBinding.action_id} Done & Next`}
                            onClick={() =>
                              void handleCompleteTabHandoff(
                                activeBinding.tab_id,
                                activeBinding.action_id
                              )
                            }
                          />
                        )}
                        <Button
                          variant="secondary"
                          size="sm"
                          isDisabled={busy}
                          icon={<KeyRound className="w-3.5 h-3.5" />}
                          label="Save Login to Vault"
                          onClick={openVaultCaptureModal}
                        />
                        {handoffActionId && !activeBinding && (
                          <Button
                            variant="primary"
                            size="sm"
                            isLoading={busy}
                            icon={<Bot className="w-3.5 h-3.5" />}
                            label={`Hand Off (#${handoffActionId})`}
                            onClick={() => void handleRelease(Number(handoffActionId))}
                          />
                        )}
                        <Button
                          variant={enqueuedBindings.length > 0 ? "primary" : "secondary"}
                          size="sm"
                          isLoading={busy}
                          icon={enqueuedBindings.length > 0 ? <Bot className="w-3.5 h-3.5" /> : undefined}
                          label={
                            enqueuedBindings.length > 0
                              ? `Finish & Start Agent Queue (${enqueuedBindings.length})`
                              : "Release Control"
                          }
                          onClick={() => void handleRelease()}
                        />
                      </>
                    )}
                  </HStack>
                </HStack>

                {/* Tab Bar */}
                <HStack gap={1.5} align="center" wrap="wrap">
                  {(status?.tabs ?? []).map((t) => {
                    const isActive = status?.active_tab?.id === t.id;
                    const binding = tabBindings[t.id];
                    const tabLabel = binding
                      ? `#${binding.action_id} · ${binding.target_domain}`.slice(0, 28)
                      : (t.title || t.url || "Tab").slice(0, 28);
                    return (
                      <HStack key={t.id} gap={1} align="center">
                        <Button
                          variant={isActive ? "primary" : "secondary"}
                          size="sm"
                          isDisabled={!isHumanControl || busy}
                          label={tabLabel}
                          onClick={() => void handleNav("activate_tab", { tab_id: t.id })}
                        />
                        {binding && (
                          <Badge
                            variant={
                              binding.queue_state === "enqueued"
                                ? "success"
                                : binding.queue_state === "verified"
                                ? "neutral"
                                : "warning"
                            }
                            label={
                              binding.queue_state === "enqueued"
                                ? "Queued"
                                : binding.queue_state === "verified"
                                ? "Done"
                                : "Verify"
                            }
                          />
                        )}
                        {(status?.tabs.length ?? 0) > 1 && isHumanControl && (
                          <Button
                            variant="ghost"
                            size="sm"
                            isIconOnly
                            label="Close tab"
                            icon={<X className="w-3 h-3" />}
                            onClick={() => void handleNav("close_tab", { tab_id: t.id })}
                          />
                        )}
                      </HStack>
                    );
                  })}
                  {status?.tab_budget && (
                    <Badge
                      variant="neutral"
                      label={`Bot ${status.tab_budget.bot_tabs_open}/${status.tab_budget.max_bot_tabs} · Human ${status.tab_budget.human_tabs_open}/${status.tab_budget.max_human_tabs}`}
                    />
                  )}
                  {isHumanControl && (
                    <Button
                      variant="ghost"
                      size="sm"
                      icon={<Plus className="w-3.5 h-3.5" />}
                      label="New Tab"
                      onClick={() => void handleNav("new_tab")}
                    />
                  )}
                </HStack>
              </VStack>
            </Card>

            {/* Main Canvas + Collapsible Sidecar */}
            <div
              style={{
                display: "grid",
                gridTemplateColumns: showSidecar ? "minmax(0, 1fr) 360px" : "minmax(0, 1fr)",
                gap: 16,
                alignItems: "start",
              }}
            >
              <Card padding={3} elevation="low">
                <VStack gap={3}>
                  {isBotControl && (
                    <Banner
                      status="info"
                      container="section"
                      title="Read-Only Observer Mode"
                      description="browser-use is actively navigating this persistent browser. Input is locked until the run finishes or you click 'Pause & Take Over'."
                    />
                  )}

                  {browserMode === "novnc_proxy" ? (
                    <div
                      ref={novncContainerRef}
                      style={{
                        width: "100%",
                        minHeight: 560,
                        aspectRatio: "16 / 10",
                        overflow: "hidden",
                        borderRadius: 8,
                        backgroundColor: "var(--ax-bg-sunken, #111827)",
                      }}
                    />
                  ) : browserRunning ? (
                    <canvas
                      ref={canvasRef}
                      tabIndex={0}
                      width={1440}
                      height={900}
                      style={{
                        width: "100%",
                        height: "auto",
                        borderRadius: 8,
                        cursor: isHumanControl ? "pointer" : "not-allowed",
                        backgroundColor: "var(--ax-bg-sunken, #111827)",
                        outline: "none",
                      }}
                      onMouseDown={(e) => {
                        e.currentTarget.focus();
                        const { x, y } = mapCanvasCoords(e);
                        sendCdpInput({
                          type: "mouse",
                          eventType: "mousePressed",
                          x,
                          y,
                          button: mouseButtonName(e.button),
                          clickCount: 1,
                        });
                      }}
                      onMouseUp={(e) => {
                        const { x, y } = mapCanvasCoords(e);
                        sendCdpInput({
                          type: "mouse",
                          eventType: "mouseReleased",
                          x,
                          y,
                          button: mouseButtonName(e.button),
                          clickCount: 1,
                        });
                      }}
                      onMouseMove={(e) => {
                        const { x, y } = mapCanvasCoords(e);
                        sendCdpInput({ type: "mouse", eventType: "mouseMoved", x, y });
                      }}
                      onWheel={(e) => {
                        const { x, y } = mapCanvasCoords(e);
                        sendCdpInput({
                          type: "mouse",
                          eventType: "mouseWheel",
                          x,
                          y,
                          deltaX: e.deltaX,
                          deltaY: e.deltaY,
                        });
                      }}
                      onKeyDown={(e) => {
                        if (!isHumanControl) return;
                        e.preventDefault();
                        const isChar = e.key.length === 1 && !e.ctrlKey && !e.metaKey;
                        sendCdpInput({
                          type: "key",
                          eventType: "keyDown",
                          key: e.key,
                          code: e.code,
                          text: isChar ? e.key : undefined,
                          windowsVirtualKeyCode: e.keyCode,
                        });
                      }}
                      onKeyUp={(e) => {
                        if (!isHumanControl) return;
                        e.preventDefault();
                        sendCdpInput({
                          type: "key",
                          eventType: "keyUp",
                          key: e.key,
                          code: e.code,
                          windowsVirtualKeyCode: e.keyCode,
                        });
                      }}
                    />
                  ) : (
                    <EmptyState
                      icon={<Monitor className="w-8 h-8" />}
                      title="Persistent Chromium Not Running"
                      description="Enable OAS_SHARED_BROWSER_ENABLED=true or click 'Take Control' to start."
                      isCompact
                    />
                  )}

                  {isHumanControl && (
                    <HStack gap={2} align="center">
                      <div style={{ flex: 1 }}>
                        <TextInput
                          label="Paste text into browser"
                          isLabelHidden
                          placeholder="Type or paste password / bio text here to send into focused browser field..."
                          value={pasteDraft}
                          onChange={(val) => setPasteDraft(val)}
                        />
                      </div>
                      <Button
                        variant="secondary"
                        size="sm"
                        label="Paste to Browser"
                        isDisabled={!pasteDraft.trim()}
                        onClick={handleCanvasPaste}
                      />
                    </HStack>
                  )}
                </VStack>
              </Card>

              {showSidecar && (
                <Card padding={4} elevation="low">
                  <VStack gap={4}>
                    <HStack justify="between" align="center">
                      <HStack gap={1.5} align="center">
                        <Sparkles className="w-4 h-4" />
                        <Heading level={3}>Domain Context</Heading>
                      </HStack>
                      <Badge variant="info" label={context?.domain || "No Domain"} />
                    </HStack>

                    <Divider />

                    {/* Saved Vault Session */}
                    <Section variant="muted" padding={3}>
                      <VStack gap={2}>
                        <HStack justify="between" align="center">
                          <Text type="label">Vault Login Status</Text>
                          <Badge
                            variant={
                              context?.session?.logged_in_confirmed || context?.session?.has_storage_state
                                ? "success"
                                : "neutral"
                            }
                            label={
                              context?.session?.logged_in_confirmed
                                ? "Logged In Confirmed"
                                : context?.session?.has_storage_state
                                ? "Cookies Synced"
                                : "Not Saved"
                            }
                          />
                        </HStack>
                        {context?.session?.portal_username && (
                          <Text type="supporting" color="secondary">
                            User: {context.session.portal_username}
                          </Text>
                        )}
                        {isHumanControl && (
                          <Button
                            variant="secondary"
                            size="sm"
                            icon={<ShieldCheck className="w-3.5 h-3.5" />}
                            label="Save Current Login to Vault"
                            onClick={openVaultCaptureModal}
                          />
                        )}
                      </VStack>
                    </Section>

                    {/* Human Verification Queue */}
                    <VStack gap={2}>
                      <HStack justify="between" align="center">
                        <Text type="label">Human Verification Queue</Text>
                        <HStack gap={1} align="center">
                          <Badge variant="warning" label={`${awaitingBindings.length} Verify`} />
                          <Badge variant="success" label={`${enqueuedBindings.length} Queued`} />
                        </HStack>
                      </HStack>
                      <HStack gap={1.5} align="center" wrap="wrap">
                        <Button
                          variant="secondary"
                          size="sm"
                          isLoading={busy}
                          isDisabled={!status?.enabled}
                          label="Load Queue"
                          onClick={() => void handleLoadHumanQueue()}
                        />
                        <Button
                          variant={includeFailedInQueue ? "primary" : "ghost"}
                          size="sm"
                          isDisabled={busy || !status?.enabled}
                          label={includeFailedInQueue ? "With Failed: ON" : "+ Failed"}
                          onClick={() => {
                            const nextVal = !includeFailedInQueue;
                            setIncludeFailedInQueue(nextVal);
                          }}
                        />
                      </HStack>
                      {activeBinding && (
                        <Section variant="muted" padding={3}>
                          <VStack gap={2}>
                            <HStack justify="between" align="center" gap={2}>
                              <Text type="label">
                                Active Tab: #{activeBinding.action_id} · {activeBinding.target_domain}
                              </Text>
                              <Badge
                                variant={activeBinding.queue_state === "enqueued" ? "success" : "warning"}
                                label={activeBinding.queue_state === "enqueued" ? "Queued" : "Verify"}
                              />
                            </HStack>
                            <Text type="supporting" color="secondary">
                              {activeBinding.needs_human_reason ||
                                `Verify login / challenge on ${activeBinding.target_domain}, then mark done to queue the agent worker for this exact tab.`}
                            </Text>
                            {activeBinding.queue_state === "awaiting_human" && isHumanControl && (
                              <Button
                                variant="primary"
                                size="sm"
                                isLoading={busy}
                                icon={<Check className="w-3.5 h-3.5" />}
                                label="Mark Done & Enqueue"
                                onClick={() =>
                                  void handleCompleteTabHandoff(
                                    activeBinding.tab_id,
                                    activeBinding.action_id
                                  )
                                }
                              />
                            )}
                          </VStack>
                        </Section>
                      )}
                      {bindingList.length > 0 ? (
                        <VStack gap={1.5}>
                          {bindingList.map((b) => {
                            const isCurrent = b.tab_id === activeTabId;
                            return (
                              <Section key={b.tab_id} variant="muted" padding={2}>
                                <HStack justify="between" align="center" gap={2}>
                                  <VStack gap={0.5}>
                                    <HStack gap={1} align="center">
                                      <Button
                                        variant={isCurrent ? "primary" : "ghost"}
                                        size="sm"
                                        isDisabled={!isHumanControl || busy}
                                        label={`#${b.action_id} · ${b.target_domain}`}
                                        onClick={() =>
                                          void handleNav("activate_tab", { tab_id: b.tab_id })
                                        }
                                      />
                                      <Badge
                                        variant={
                                          b.queue_state === "enqueued"
                                            ? "success"
                                            : b.queue_state === "verified"
                                            ? "neutral"
                                            : "warning"
                                        }
                                        label={
                                          b.queue_state === "enqueued"
                                            ? "Queued"
                                            : b.queue_state === "verified"
                                            ? "Done"
                                            : "Verify"
                                        }
                                      />
                                    </HStack>
                                    {b.needs_human_reason && (
                                      <Text type="supporting" color="secondary">
                                        {b.needs_human_reason.slice(0, 72)}
                                      </Text>
                                    )}
                                  </VStack>
                                  {b.queue_state === "awaiting_human" && isHumanControl && (
                                    <Button
                                      variant="primary"
                                      size="sm"
                                      isLoading={busy}
                                      icon={<Check className="w-3 h-3" />}
                                      label="Mark Done"
                                      onClick={() =>
                                        void handleCompleteTabHandoff(b.tab_id, b.action_id)
                                      }
                                    />
                                  )}
                                </HStack>
                              </Section>
                            );
                          })}
                          {enqueuedBindings.length > 0 && isHumanControl && (
                            <Button
                              variant="primary"
                              size="sm"
                              isLoading={busy}
                              icon={<Bot className="w-3.5 h-3.5" />}
                              label={`Finish & Start Agent Queue (${enqueuedBindings.length})`}
                              onClick={() => void handleRelease()}
                            />
                          )}
                        </VStack>
                      ) : (
                        <Text type="supporting" color="secondary">
                          Click Load Queue to open all tasks needing human verification in tabs.
                        </Text>
                      )}
                    </VStack>

                    <Divider />

                    {/* Queued Actions for Current Domain */}
                    <VStack gap={2}>
                      <Text type="label">Backlink Actions for Domain</Text>
                      {context && context.actions.length > 0 ? (
                        <>
                          <Selector
                            label="Select Action for Bot Handoff"
                            options={context.actions.map((a) => ({
                              value: String(a.id),
                              label: `#${a.id} · ${a.funnel} (${a.status})`,
                            }))}
                            value={handoffActionId}
                            onChange={(val) => setHandoffActionId(val)}
                          />
                          {context.actions.slice(0, 4).map((a) => (
                            <Section key={a.id} variant="muted" padding={2}>
                              <HStack justify="between" align="center" gap={2}>
                                <VStack gap={0}>
                                  <Text type="label">Action #{a.id}</Text>
                                  <StatusBadge value={a.status} />
                                </VStack>
                                <Button
                                  variant="primary"
                                  size="sm"
                                  isDisabled={!isHumanControl || busy}
                                  icon={<Play className="w-3 h-3" />}
                                  label="Hand Off"
                                  onClick={() => void handleRelease(a.id)}
                                />
                              </HStack>
                            </Section>
                          ))}
                        </>
                      ) : (
                        <Text type="supporting" color="secondary">
                          No BacklinkActions matched this domain yet.
                        </Text>
                      )}
                    </VStack>

                    <Divider />

                    {/* Brand Kit 1-Click Copy */}
                    <VStack gap={2}>
                      <Text type="label">Brand Kit Quick Copy</Text>
                      {(
                        [
                          ["Site Name", context?.brand_kit?.site_name],
                          ["Site URL", context?.brand_kit?.site_url],
                          ["Support Email", context?.brand_kit?.support_email],
                          ["Tagline", context?.brand_kit?.tagline],
                          ["Short Desc", context?.brand_kit?.short_description],
                          ["Long Desc", context?.brand_kit?.long_description],
                        ] as Array<[string, string | undefined]>
                      ).map(([lbl, val]) =>
                        val ? (
                          <Section key={lbl} variant="muted" padding={2}>
                            <HStack justify="between" align="center" gap={2}>
                              <VStack gap={0}>
                                <Text type="supporting" color="secondary">
                                  {lbl}
                                </Text>
                                <Text type="body">{val.slice(0, 90)}</Text>
                              </VStack>
                              <Button
                                variant="ghost"
                                size="sm"
                                isIconOnly
                                label={`Copy ${lbl}`}
                                icon={<ClipboardCopy className="w-3.5 h-3.5" />}
                                onClick={() => void copyField(lbl, val)}
                              />
                            </HStack>
                          </Section>
                        ) : null
                      )}
                    </VStack>
                  </VStack>
                </Card>
              )}
            </div>
          </VStack>

          {/* Save Login to Vault Modal */}
          <Dialog
            isOpen={showVaultModal}
            onOpenChange={setShowVaultModal}
            width={480}
            purpose="form"
            padding={0}
          >
            <form onSubmit={(e) => void handleSaveVault(e)}>
              <Layout
                height="auto"
                header={
                  <DialogHeader
                    title="Save Login Session to Vault"
                    subtitle="Marks domain login confirmed and encrypts optional credentials via VaultCrypto"
                    onOpenChange={setShowVaultModal}
                    hasDivider
                  />
                }
                content={
                  <LayoutContent padding={4}>
                    <FormLayout>
                      <TextInput
                        label="Platform Name"
                        value={vaultPlatform}
                        onChange={(val) => setVaultPlatform(val)}
                      />
                      <TextInput
                        label="Login Email"
                        type="email"
                        value={vaultEmail}
                        onChange={(val) => setVaultEmail(val)}
                      />
                      <TextInput
                        label="Profile / Submission URL"
                        type="url"
                        value={vaultProfileUrl}
                        onChange={(val) => setVaultProfileUrl(val)}
                      />
                      <TextInput
                        label="Username (optional)"
                        value={vaultUsername}
                        onChange={(val) => setVaultUsername(val)}
                      />
                      <TextInput
                        label="Password (optional — encrypted in Vault)"
                        type="password"
                        value={vaultPassword}
                        onChange={(val) => setVaultPassword(val)}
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
                        onClick={() => setShowVaultModal(false)}
                      />
                      <Button
                        type="submit"
                        variant="primary"
                        isLoading={savingVault}
                        label={savingVault ? "Saving..." : "Save to Vault"}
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
