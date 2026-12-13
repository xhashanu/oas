import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import RFB from "@novnc/novnc";
import {
  ArrowLeft,
  ArrowRight,
  Bot,
  Check,
  Globe,
  Hand,
  Monitor,
  PanelRightClose,
  PanelRightOpen,
  Plus,
  RefreshCw,
  RotateCw,
  ShieldCheck,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import { AspectRatio } from "@astryxdesign/core/AspectRatio";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Collapsible } from "@astryxdesign/core/Collapsible";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import {
  Layout,
  LayoutContent,
  LayoutFooter,
  LayoutHeader,
  LayoutPanel,
} from "@astryxdesign/core/Layout";
import { List, ListItem } from "@astryxdesign/core/List";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { MoreMenu } from "@astryxdesign/core/MoreMenu";
import { Section } from "@astryxdesign/core/Section";
import { HStack, StackItem, VStack } from "@astryxdesign/core/Stack";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { useMediaQuery } from "@astryxdesign/core/hooks";
import {
  api,
  SharedBrowserContext,
  SharedBrowserStatus,
} from "../api/client";
import { HumanActionGuide } from "../components/HumanActionGuide";
import { Sheet } from "../components/Sheet";
import { LoadingState } from "../components/ui";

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
  const isCompactViewport = useMediaQuery("(max-width: 1120px)");
  const [status, setStatus] = useState<SharedBrowserStatus | null>(null);
  const [context, setContext] = useState<SharedBrowserContext | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [addressInput, setAddressInput] = useState("");
  const [showSidecar, setShowSidecar] = useState(true);
  const [mobileGuideOpen, setMobileGuideOpen] = useState(false);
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

  // Apply external intent ("Open in Live Browser" / "Load Needs-Human Tabs")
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
              ? `Opened ${res.loaded_count} waiting task tab(s)`
              : "No waiting human tasks found right now"
          );
          void loadStatus();
        })
        .catch((err) => {
          onNotify(
            err instanceof Error ? err.message : "Failed to load waiting tasks",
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
          onNotify("You now control the Live Browser");
          void loadStatus();
        })
        .catch((err) => {
          onNotify(err instanceof Error ? err.message : "Failed to take control", "error");
        })
        .finally(() => setBusy(false));
    }
  }, [initialIntent, onClearInitialIntent, onNotify, loadStatus]);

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
      const parsedActionId =
        activeBinding?.action_id ?? (handoffActionId ? Number(handoffActionId) : undefined);
      const next = await api.takeBrowserControl({
        tab_id: activeTabId || undefined,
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
          ? "Paused assistant and gave you browser control"
          : "You now control the Live Browser"
      );
      void loadStatus();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not take control", "error");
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
          ? `Assistant is continuing with task #${withHandoffActionId}`
          : enqueuedBindings.length > 0
          ? `Assistant is continuing with ${enqueuedBindings.length} finished tab(s)`
          : "Browser released and login cookies saved"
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
          ? `Opened ${res.loaded_count} waiting task tab(s) — follow the steps on the right`
          : "No waiting human tasks found"
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load waiting tasks", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleCompleteTabHandoff = async (targetTabId?: string, actionIdOverride?: number) => {
    const tabIdToComplete = targetTabId || activeTabId;
    if (!tabIdToComplete) {
      onNotify("No active tab selected", "error");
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
          ? `Saved & queued task #${res.action.id}. ${res.remaining_count} tab(s) left.`
          : `Saved & queued task #${res.action.id}. Click 'Finish & Resume Assistant' when ready.`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not finish tab", "error");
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
      onNotify(`Cleaned up ${closedCount} idle browser tab(s)`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to clean up idle tabs", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleOmitSite = async (reason: "ip_blocked" | "broken_site" | "discarded") => {
    const rawDomain = (context?.domain || activeUrl || "").trim();
    if (!rawDomain || rawDomain === "about:blank") {
      onNotify("No active website loaded to skip", "error");
      return;
    }
    setBusy(true);
    try {
      const res = await api.omitDomainByName({
        domain_or_url: rawDomain,
        reason,
        notes: "Skipped from Live Browser Guide",
      });
      onNotify(`Skipped ${res.domain.domain} and closed ${res.closed_tabs.length} tab(s)`);
      await loadStatus();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to skip website", "error");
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
      onNotify(`Saved login for ${String(res.target_domain || "website")}`);
      setShowVaultModal(false);
      await loadStatus();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save login", "error");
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

  const sendTextToBrowser = (text: string, label: string) => {
    if (!text) return;
    if (!isHumanControl) {
      onNotify("Click 'Take Control of Browser' first before typing into the page.", "error");
      return;
    }
    if (browserMode === "novnc_proxy") {
      rfbRef.current?.clipboardPasteFrom(text);
    } else {
      sendCdpInput({ type: "insertText", text });
    }
    onNotify(`Typed ${label} into focused browser field`);
  };

  const handleCanvasPaste = () => {
    if (!pasteDraft.trim()) return;
    sendTextToBrowser(pasteDraft, "text");
    setPasteDraft("");
  };

  const primaryContextAction =
    context?.bound_action ??
    (handoffActionId
      ? context?.actions.find((a) => String(a.id) === handoffActionId) ?? context?.actions[0]
      : context?.actions[0]) ??
    null;

  const handleManualSubmitFromBrowser = async (data: {
    resultUrl: string;
    relAttribute: string;
    notes: string;
  }) => {
    const targetId = activeBinding?.action_id ?? primaryContextAction?.id;
    if (!targetId) {
      onNotify("No active task matched this website", "error");
      return;
    }
    setBusy(true);
    try {
      await api.completeManualBacklinkAction(targetId, {
        result_url: data.resultUrl || undefined,
        rel_attribute: data.relAttribute,
        notes: data.notes || undefined,
      });
      onNotify(`Saved submitted link for task #${targetId}`);
      await loadStatus();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not save submitted link", "error");
    } finally {
      setBusy(false);
    }
  };

  const handleClearDomainSession = async (domain: string) => {
    setBusy(true);
    try {
      await api.clearBacklinkSession(domain);
      onNotify(`Cleared saved cookies for ${domain}`);
      await loadStatus();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not clear saved cookies", "error");
    } finally {
      setBusy(false);
    }
  };

  if (loading && !status) {
    return <LoadingState text="Connecting to Live Browser..." />;
  }

  const proxyStatusLabel = !status?.proxy?.enabled
    ? "Direct connection (no proxy)"
    : status.proxy.fail_closed && status.proxy.last_test_ok === false
    ? `Proxy offline (${status.proxy.label})`
    : status.proxy.last_tested_ip
    ? `Proxy active (${status.proxy.last_tested_ip})`
    : `Proxy: ${status.proxy.label}`;

  const moreMenuItems = [
    {
      label: bindingList.length > 0 ? `Reload waiting tasks (${bindingList.length})` : "Open waiting human tasks",
      onClick: () => void handleLoadHumanQueue(),
    },
    {
      label: includeFailedInQueue ? "Exclude failed tasks from queue" : "Include failed tasks in queue",
      onClick: () => setIncludeFailedInQueue((v) => !v),
    },
    {
      label: "Save current website login",
      isDisabled: !isHumanControl || busy,
      onClick: openVaultCaptureModal,
    },
    {
      label: "Clean up idle tabs",
      isDisabled: !isHumanControl || busy,
      onClick: () => void handlePruneTabs(),
    },
    {
      label: "Browser & proxy settings",
      onClick: () => onNavigate("settings?tile=browser"),
    },
  ];

  const guidePanelContent = (
    <VStack gap={4}>
      <HStack justify="between" align="center" gap={2} wrap="wrap">
        <VStack gap={0.5}>
          <Heading level={3}>Step-by-Step Guide</Heading>
          <Text type="supporting" color="secondary">
            {context?.domain ? `Current site: ${context.domain}` : "Waiting for a website tab"}
          </Text>
        </VStack>
        <Badge
          variant={
            context?.session?.logged_in_confirmed || context?.session?.has_storage_state
              ? "success"
              : "neutral"
          }
          label={
            context?.session?.logged_in_confirmed
              ? "Signed in"
              : context?.session?.has_storage_state
              ? "Cookies saved"
              : "Not saved yet"
          }
        />
      </HStack>

      {bindingList.length > 0 && (
        <Section variant="muted" padding={3}>
          <VStack gap={2}>
            <HStack justify="between" align="center" wrap="wrap" gap={2}>
              <Text type="label">Waiting Tasks Queue</Text>
              <HStack gap={1.5}>
                <Badge variant="warning" label={`${awaitingBindings.length} waiting`} />
                {enqueuedBindings.length > 0 && (
                  <Badge variant="success" label={`${enqueuedBindings.length} ready`} />
                )}
              </HStack>
            </HStack>
            <List density="compact" hasDividers edge="flush">
              {bindingList.map((b, idx) => (
                <ListItem
                  key={b.tab_id}
                  isSelected={b.tab_id === activeTabId}
                  label={`${idx + 1}. ${b.target_domain}`}
                  startContent={
                    <StatusDot
                      variant={
                        b.queue_state === "enqueued"
                          ? "success"
                          : b.queue_state === "verified"
                          ? "neutral"
                          : "warning"
                      }
                      label={b.queue_state}
                    />
                  }
                  endContent={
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
                          : "To do"
                      }
                    />
                  }
                  onClick={
                    isHumanControl && !busy
                      ? () => void handleNav("activate_tab", { tab_id: b.tab_id })
                      : undefined
                  }
                />
              ))}
            </List>
          </VStack>
        </Section>
      )}

      <HumanActionGuide
        action={primaryContextAction}
        targetDomain={context?.domain ?? activeBinding?.target_domain}
        targetUrl={activeUrl || activeBinding?.launch_url}
        needsHumanReason={
          activeBinding?.needs_human_reason ?? primaryContextAction?.needs_human_reason
        }
        brandKit={context?.brand_kit}
        session={context?.session}
        credentials={context?.credentials ?? []}
        mode="live_browser"
        browserEnabled={browserEnabled}
        isHumanControl={isHumanControl}
        isBotControl={isBotControl}
        busy={busy}
        onNotify={onNotify}
        onTakeBrowserControl={handleTakeControl}
        onInsertTextIntoBrowser={sendTextToBrowser}
        onCompleteTabHandoff={
          activeBinding
            ? () => handleCompleteTabHandoff(activeBinding.tab_id, activeBinding.action_id)
            : undefined
        }
        onResumeAutomation={
          !activeBinding && (handoffActionId || primaryContextAction)
            ? () => handleRelease(Number(handoffActionId || primaryContextAction?.id))
            : undefined
        }
        onSubmitManualResult={
          activeBinding || primaryContextAction ? handleManualSubmitFromBrowser : undefined
        }
        onOmitSite={context?.domain || activeUrl ? handleOmitSite : undefined}
        onOpenVaultModal={openVaultCaptureModal}
        onClearDomainSession={handleClearDomainSession}
      />

      <Collapsible trigger={<Text type="label">Connection &amp; browser status</Text>} defaultIsOpen={false}>
        <Section variant="muted" padding={3}>
          <MetadataList columns={1}>
            <MetadataListItem label="Live stream">
              {streamConnected ? `Connected (${browserMode})` : "Disconnected"}
            </MetadataListItem>
            <MetadataListItem label="Proxy">{proxyStatusLabel}</MetadataListItem>
            {status?.tab_budget && (
              <MetadataListItem label="Open tabs">
                Human {status.tab_budget.human_tabs_open}/{status.tab_budget.max_human_tabs},
                Assistant {status.tab_budget.bot_tabs_open}/{status.tab_budget.max_bot_tabs}
              </MetadataListItem>
            )}
          </MetadataList>
        </Section>
      </Collapsible>
    </VStack>
  );

  const headerControls = (
    <HStack gap={2} align="center" wrap="wrap">
      <HStack gap={1.5} align="center">
        <StatusDot
          variant={isHumanControl ? "success" : isBotControl ? "warning" : "neutral"}
          label={leaseState}
        />
        <Text type="supporting" color="secondary">
          {isHumanControl
            ? status?.lease.remaining_seconds != null
              ? `You control browser (${Math.ceil(status.lease.remaining_seconds / 60)}m left)`
              : "You control browser"
            : isBotControl
            ? "Assistant is running"
            : "Browser ready"}
        </Text>
      </HStack>

      {isCompactViewport ? (
        <Button
          variant="secondary"
          size="sm"
          icon={<Icon icon={PanelRightOpen} size="xsm" />}
          label="Open Step Guide"
          onClick={() => setMobileGuideOpen(true)}
        />
      ) : (
        <Button
          variant="secondary"
          size="sm"
          icon={<Icon icon={showSidecar ? PanelRightClose : PanelRightOpen} size="xsm" />}
          label={showSidecar ? "Hide Guide" : "Show Guide"}
          onClick={() => setShowSidecar((v) => !v)}
        />
      )}

      <Button
        variant="ghost"
        size="sm"
        isIconOnly
        label="Refresh browser status"
        icon={<Icon icon={RefreshCw} size="xsm" />}
        onClick={() => void loadStatus()}
      />

      <MoreMenu items={moreMenuItems} label="More browser options" variant="secondary" size="sm" />
    </HStack>
  );

  return (
    <>
      <Layout
        height="auto"
        padding={0}
        header={
          embedded ? undefined : (
            <LayoutHeader hasDivider>
              <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
                <VStack gap={0.5}>
                  <Heading level={1}>Live Browser</Heading>
                  <Text type="supporting" color="secondary">
                    Shared browser screen where you can sign in, solve checks, and hand tasks back
                    to your assistant
                  </Text>
                </VStack>
                {headerControls}
              </HStack>
            </LayoutHeader>
          )
        }
        content={
          <LayoutContent padding={0}>
            <VStack gap={4}>
              {embedded && (
                <HStack justify="between" align="center" gap={2} wrap="wrap">
                  <HStack gap={2} align="center">
                    <Badge
                      variant={streamConnected ? "success" : "neutral"}
                      label={streamConnected ? "Screen live" : "Connecting screen"}
                    />
                    <Button
                      variant="ghost"
                      size="sm"
                      icon={
                        <Icon
                          icon={
                            status?.proxy?.enabled
                              ? status.proxy.last_test_ok === false
                                ? WifiOff
                                : Wifi
                              : Globe
                          }
                          size="xsm"
                        />
                      }
                      label={proxyStatusLabel}
                      onClick={() => onNavigate("settings?tile=browser")}
                    />
                  </HStack>
                  {headerControls}
                </HStack>
              )}

              {!status?.enabled && (
                <Banner
                  status="warning"
                  container="card"
                  title="Built-in Live Browser is turned off"
                  description="You can still complete waiting tasks in your own browser using the step-by-step guide on the right (or ask an admin to enable OAS_SHARED_BROWSER_ENABLED)."
                />
              )}

              {status?.enabled && !status.running && (
                <Banner
                  status="info"
                  container="card"
                  title="Browser ready to start"
                  description={
                    status.mode === "novnc_proxy"
                      ? "Waiting for the browser container to finish starting."
                      : "Click 'Take Control of Browser' below to open the shared browser window."
                  }
                />
              )}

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
                        icon={<Icon icon={ArrowLeft} size="sm" />}
                        onClick={() => void handleNav("back")}
                      />
                      <Button
                        variant="secondary"
                        size="sm"
                        isIconOnly
                        isDisabled={!isHumanControl || busy}
                        label="Forward"
                        icon={<Icon icon={ArrowRight} size="sm" />}
                        onClick={() => void handleNav("forward")}
                      />
                      <Button
                        variant="secondary"
                        size="sm"
                        isIconOnly
                        isDisabled={!isHumanControl || busy}
                        label="Reload"
                        icon={<Icon icon={RotateCw} size="sm" />}
                        onClick={() => void handleNav("reload")}
                      />
                    </HStack>

                    <StackItem size="fill">
                      <form
                        onSubmit={(e) => {
                          e.preventDefault();
                          if (addressInput.trim()) {
                            void handleNav("goto", { url: addressInput.trim() });
                          }
                        }}
                      >
                        <HStack gap={2} align="center">
                          <StackItem size="fill">
                            <TextInput
                              label="Website address"
                              isLabelHidden
                              type="url"
                              placeholder="https://example.com"
                              isDisabled={!isHumanControl}
                              value={addressInput}
                              onChange={(val) => setAddressInput(val)}
                            />
                          </StackItem>
                          <Button
                            type="submit"
                            variant="secondary"
                            size="sm"
                            isDisabled={!isHumanControl || busy || !addressInput.trim()}
                            label="Go"
                          />
                        </HStack>
                      </form>
                    </StackItem>

                    <HStack gap={2} align="center" wrap="wrap">
                      {!isHumanControl ? (
                        <>
                          <Button
                            variant="secondary"
                            size="sm"
                            isLoading={busy}
                            isDisabled={!status?.enabled}
                            icon={<Icon icon={Monitor} size="xsm" />}
                            label={
                              bindingList.length > 0
                                ? `Reload Waiting Tasks (${bindingList.length})`
                                : "Open Waiting Tasks"
                            }
                            onClick={() => void handleLoadHumanQueue()}
                          />
                          <Button
                            variant={isBotControl ? "destructive" : "primary"}
                            size="sm"
                            isLoading={busy}
                            isDisabled={!status?.enabled}
                            icon={<Icon icon={Hand} size="xsm" />}
                            label={
                              isBotControl
                                ? "Pause Assistant & Take Control"
                                : "Take Control of Browser"
                            }
                            onClick={() => void handleTakeControl()}
                          />
                        </>
                      ) : (
                        <>
                          {activeBinding && activeBinding.queue_state === "awaiting_human" && (
                            <Button
                              variant="primary"
                              size="sm"
                              isLoading={busy}
                              icon={<Icon icon={Check} size="xsm" />}
                              label="I'm Done with This Tab"
                              onClick={() =>
                                void handleCompleteTabHandoff(
                                  activeBinding.tab_id,
                                  activeBinding.action_id
                                )
                              }
                            />
                          )}
                          <Button
                            variant={
                              enqueuedBindings.length > 0 &&
                              activeBinding?.queue_state !== "awaiting_human"
                                ? "primary"
                                : "secondary"
                            }
                            size="sm"
                            isLoading={busy}
                            icon={
                              enqueuedBindings.length > 0 ? (
                                <Icon icon={Bot} size="xsm" />
                              ) : undefined
                            }
                            label={
                              enqueuedBindings.length > 0
                                ? `Finish & Resume Assistant (${enqueuedBindings.length})`
                                : "Release Browser"
                            }
                            onClick={() => void handleRelease()}
                          />
                        </>
                      )}
                    </HStack>
                  </HStack>

                  {(status?.tabs?.length ?? 0) > 0 && (
                    <HStack gap={1.5} align="center" wrap="wrap">
                      {(status?.tabs ?? []).map((t) => {
                        const isActive = status?.active_tab?.id === t.id;
                        const binding = tabBindings[t.id];
                        const tabLabel = binding
                          ? binding.target_domain.slice(0, 24)
                          : (t.title || t.url || "New Tab").slice(0, 24);
                        return (
                          <HStack key={t.id} gap={1} align="center">
                            <Button
                              variant={isActive ? "primary" : "secondary"}
                              size="sm"
                              isDisabled={!isHumanControl || busy}
                              label={tabLabel}
                              onClick={() => void handleNav("activate_tab", { tab_id: t.id })}
                            />
                            {(status?.tabs.length ?? 0) > 1 && isHumanControl && (
                              <Button
                                variant="ghost"
                                size="sm"
                                isIconOnly
                                label="Close tab"
                                icon={<Icon icon={X} size="xsm" />}
                                onClick={() => void handleNav("close_tab", { tab_id: t.id })}
                              />
                            )}
                          </HStack>
                        );
                      })}
                      {isHumanControl && (
                        <Button
                          variant="ghost"
                          size="sm"
                          icon={<Icon icon={Plus} size="xsm" />}
                          label="New Tab"
                          onClick={() => void handleNav("new_tab")}
                        />
                      )}
                    </HStack>
                  )}
                </VStack>
              </Card>

              <Card padding={3} elevation="low">
                <VStack gap={3}>
                  {isBotControl && (
                    <Banner
                      status="info"
                      container="section"
                      title="Read-Only View While Assistant Works"
                      description="Your assistant is using this browser right now. Click 'Pause Assistant & Take Control' above if you need to step in."
                    />
                  )}

                  {browserMode === "novnc_proxy" ? (
                    <AspectRatio ratio={16 / 10}>
                      <div
                        ref={novncContainerRef}
                        className="h-full w-full overflow-hidden rounded-lg bg-[var(--color-background-muted)]"
                      />
                    </AspectRatio>
                  ) : browserRunning ? (
                    <AspectRatio ratio={16 / 10}>
                      <canvas
                        ref={canvasRef}
                        tabIndex={0}
                        width={1440}
                        height={900}
                        className={`h-full w-full rounded-lg bg-[var(--color-background-muted)] outline-none ${
                          isHumanControl ? "cursor-pointer" : "cursor-not-allowed"
                        }`}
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
                    </AspectRatio>
                  ) : (
                    <EmptyState
                      icon={<Icon icon={Monitor} size="lg" color="secondary" />}
                      title="Built-in browser is not open yet"
                      description="Click 'Take Control of Browser' above to launch it, or follow the external browser option in the guide."
                      isCompact
                    />
                  )}

                  {isHumanControl && (
                    <HStack gap={2} align="center">
                      <StackItem size="fill">
                        <TextInput
                          label="Type custom text into browser"
                          isLabelHidden
                          placeholder="Need to send custom text? Type it here and click Send to Page..."
                          value={pasteDraft}
                          onChange={(val) => setPasteDraft(val)}
                        />
                      </StackItem>
                      <Button
                        variant="secondary"
                        size="sm"
                        label="Send to Page"
                        isDisabled={!pasteDraft.trim()}
                        onClick={handleCanvasPaste}
                      />
                    </HStack>
                  )}
                </VStack>
              </Card>
            </VStack>
          </LayoutContent>
        }
        end={
          !isCompactViewport && showSidecar ? (
            <LayoutPanel
              width={420}
              hasDivider
              padding={4}
              isScrollable
              label="Step-by-step human action guide"
            >
              {guidePanelContent}
            </LayoutPanel>
          ) : undefined
        }
      />

      {isCompactViewport && (
        <Sheet
          open={mobileGuideOpen}
          onOpenChange={setMobileGuideOpen}
          title="Step-by-Step Guide"
          widthClass="sm:max-w-xl"
        >
          {guidePanelContent}
        </Sheet>
      )}

      {/* Save Login Modal */}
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
                title="Save Website Login"
                subtitle="Saves your active login session and optional password safely so automation can reuse it"
                onOpenChange={setShowVaultModal}
                hasDivider
              />
            }
            content={
              <LayoutContent padding={4}>
                <FormLayout>
                  <TextInput
                    label="Website or Platform Name"
                    value={vaultPlatform}
                    onChange={(val) => setVaultPlatform(val)}
                  />
                  <TextInput
                    label="Email Used to Sign In"
                    type="email"
                    value={vaultEmail}
                    onChange={(val) => setVaultEmail(val)}
                  />
                  <TextInput
                    label="Profile or Listing Page URL"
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
                    label="Password (optional — stored encrypted)"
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
                    icon={<Icon icon={ShieldCheck} size="xsm" />}
                    label={savingVault ? "Saving..." : "Save Login"}
                  />
                </HStack>
              </LayoutFooter>
            }
          />
        </form>
      </Dialog>
    </>
  );
}
