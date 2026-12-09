import { useCallback, useEffect, useRef, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { ToastViewport, useToast } from "@astryxdesign/core/Toast";
import {
  api,
  getStoredJwt,
  OverviewResponse,
  registerUnauthorizedHandler,
  setStoredJwt,
  VerifierStatusResponse,
} from "./api/client";
import { AppShell } from "./components/AppShell";
import { CommandPalette, type PaletteQuickAction } from "./components/CommandPalette";
import { ThemeProvider } from "./components/ThemeProvider";
import { BacklinkStudioView, type BacklinkStudioSubtab } from "./views/BacklinkStudioView";
import { DomainsView } from "./views/DomainsView";
import { GoalsCodeView, type GoalsCodeSubtab } from "./views/GoalsCodeView";
import { InboxView, type InboxSubtab } from "./views/InboxView";
import { type LiveBrowserIntent } from "./views/LiveBrowserView";
import { LoginView } from "./views/LoginView";
import { OverviewView } from "./views/OverviewView";
import { ProfilesVaultView } from "./views/ProfilesVaultView";
import { SeoAnalyticsView, type SeoAnalyticsSubtab } from "./views/SeoAnalyticsView";
import { SettingsView, type SettingsTileId } from "./views/SettingsView";

const TABS = [
  "dashboard",
  "domains",
  "inbox",
  "backlinks",
  "vault",
  "seo",
  "goals",
  "settings",
] as const;

type TabId = (typeof TABS)[number];

interface ParsedRoute {
  tab: TabId;
  subtab?: string;
  tile?: SettingsTileId;
  domainId?: number;
  preset?: string;
  statusFilter?: string;
}

function parseRouteString(rawInput: string): ParsedRoute {
  const cleaned = rawInput.replace(/^#\/?/, "");
  const [pathPartRaw, queryPart = ""] = cleaned.split("?");
  const pathPart = pathPartRaw.trim().toLowerCase();
  const params = new URLSearchParams(queryPart);

  const subtabParam = params.get("subtab") ?? undefined;
  const tileParam = (params.get("tile") as SettingsTileId | null) ?? undefined;
  const domainIdRaw = params.get("domainId");
  const domainId = domainIdRaw && Number.isFinite(Number(domainIdRaw)) ? Number(domainIdRaw) : undefined;
  const preset = params.get("preset") ?? undefined;
  const statusFilter = params.get("status") ?? undefined;

  // Legacy hash route aliases preserved for seamless links and bookmarks
  switch (pathPart) {
    case "":
    case "overview":
    case "dashboard":
      return { tab: "dashboard" };
    case "prospects":
    case "domains":
      return { tab: "domains", domainId };
    case "mailbox":
      return { tab: "inbox", subtab: subtabParam ?? "mailbox" };
    case "replies":
      return { tab: "inbox", subtab: subtabParam ?? "replies" };
    case "inbox":
      return { tab: "inbox", subtab: subtabParam ?? "mailbox" };
    case "live_browser":
      return { tab: "backlinks", subtab: "live_browser" };
    case "drafts":
      return { tab: "backlinks", subtab: "drafts" };
    case "backlinks":
      return { tab: "backlinks", subtab: subtabParam ?? "pipeline", preset };
    case "vault":
      return { tab: "vault", statusFilter };
    case "growth":
      return { tab: "seo", subtab: subtabParam ?? "trends" };
    case "seo_studio":
      return { tab: "seo", subtab: subtabParam ?? "audit" };
    case "catalog":
      return { tab: "seo", subtab: subtabParam ?? "catalog" };
    case "seo":
      return { tab: "seo", subtab: subtabParam ?? "trends" };
    case "engineering":
      return { tab: "goals", subtab: subtabParam ?? "prs" };
    case "goals":
      return { tab: "goals", subtab: subtabParam ?? "goals" };
    case "workspaces":
      return { tab: "settings", tile: "workspaces" };
    case "queries":
      return { tab: "settings", tile: "discovery" };
    case "jobs":
      return { tab: "settings", tile: "system" };
    case "settings":
      return { tab: "settings", tile: tileParam };
    default: {
      const matched = TABS.find((t) => t === pathPart);
      return { tab: matched ?? "dashboard" };
    }
  }
}

function DashboardApp() {
  const [authed, setAuthed] = useState<boolean>(() => Boolean(getStoredJwt()));
  const initialParsed = parseRouteString(window.location.hash);

  const [tab, setTab] = useState<TabId>(initialParsed.tab);
  const [inboxSubtab, setInboxSubtab] = useState<InboxSubtab>(
    (initialParsed.subtab as InboxSubtab | undefined) ?? "mailbox"
  );
  const [backlinksSubtab, setBacklinksSubtab] = useState<BacklinkStudioSubtab>(
    (initialParsed.subtab as BacklinkStudioSubtab | undefined) ?? "pipeline"
  );
  const [seoSubtab, setSeoSubtab] = useState<SeoAnalyticsSubtab>(
    (initialParsed.subtab as SeoAnalyticsSubtab | undefined) ?? "trends"
  );
  const [goalsSubtab, setGoalsSubtab] = useState<GoalsCodeSubtab>(
    (initialParsed.subtab as GoalsCodeSubtab | undefined) ?? "goals"
  );
  const [settingsTile, setSettingsTile] = useState<SettingsTileId | null>(
    initialParsed.tile ?? null
  );
  const [domainIntentId, setDomainIntentId] = useState<number | null>(
    initialParsed.domainId ?? null
  );
  const [vaultStatusFilter, setVaultStatusFilter] = useState<string | null>(
    initialParsed.statusFilter ?? null
  );

  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [verifierStatus, setVerifierStatus] = useState<VerifierStatusResponse | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [cmdOpen, setCmdOpen] = useState(false);
  const [mailboxTarget, setMailboxTarget] = useState<{ accountId?: number; threadId?: string } | null>(
    null
  );
  const [composeToEmail, setComposeToEmail] = useState<string | null>(null);
  const [seoAuditUrl, setSeoAuditUrl] = useState<string | null>(null);
  const [liveBrowserIntent, setLiveBrowserIntent] = useState<LiveBrowserIntent | null>(null);
  const [backlinkIntent, setBacklinkIntent] = useState<{
    preset?: string;
    openDiscoverFunnel?: string;
    openBrandKit?: boolean;
  } | null>(initialParsed.preset ? { preset: initialParsed.preset } : null);
  const wsRef = useRef<WebSocket | null>(null);

  const showToast = useToast();

  const notify = useCallback(
    (msg: string, kind: "info" | "error" = "info") => {
      showToast({
        body: msg,
        type: kind === "error" ? "error" : "info",
      });
    },
    [showToast]
  );

  const applyParsedRoute = useCallback((parsed: ParsedRoute) => {
    setTab(parsed.tab);
    if (parsed.tab === "inbox") {
      setInboxSubtab((parsed.subtab as InboxSubtab | undefined) ?? "mailbox");
    } else if (parsed.tab === "backlinks") {
      setBacklinksSubtab((parsed.subtab as BacklinkStudioSubtab | undefined) ?? "pipeline");
      if (parsed.preset) {
        setBacklinkIntent({ preset: parsed.preset });
      }
    } else if (parsed.tab === "seo") {
      setSeoSubtab((parsed.subtab as SeoAnalyticsSubtab | undefined) ?? "trends");
    } else if (parsed.tab === "goals") {
      setGoalsSubtab((parsed.subtab as GoalsCodeSubtab | undefined) ?? "goals");
    } else if (parsed.tab === "settings") {
      setSettingsTile(parsed.tile ?? null);
    } else if (parsed.tab === "domains" && parsed.domainId) {
      setDomainIntentId(parsed.domainId);
    } else if (parsed.tab === "vault" && parsed.statusFilter) {
      setVaultStatusFilter(parsed.statusFilter);
    }
  }, []);

  const navigate = useCallback(
    (next: string) => {
      const parsed = parseRouteString(next);
      applyParsedRoute(parsed);
      const q = next.includes("?") ? `?${next.split("?")[1]}` : "";
      window.location.hash = `#/${parsed.tab}${
        parsed.tab === "settings" && parsed.tile && !q
          ? `?tile=${parsed.tile}`
          : parsed.subtab && !q
            ? `?subtab=${parsed.subtab}`
            : q
      }`;
    },
    [applyParsedRoute]
  );

  useEffect(() => {
    const onHashChange = () => {
      const parsed = parseRouteString(window.location.hash);
      applyParsedRoute(parsed);
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, [applyParsedRoute]);

  const loadOverview = useCallback(async () => {
    if (!getStoredJwt()) return;
    try {
      const [ov, vs] = await Promise.all([
        api.getOverview(7),
        api.getVerifierStatus().catch(() => null),
      ]);
      setOverview(ov);
      if (vs) setVerifierStatus(vs);
    } catch {
      // Unauthorized handled globally via callback
    }
  }, []);

  useEffect(() => {
    registerUnauthorizedHandler(() => {
      setAuthed(false);
      wsRef.current?.close();
    });
  }, []);

  useEffect(() => {
    if (!authed) return;
    void loadOverview();

    let cancelled = false;
    let reconnectTimer: number | undefined;

    const connectWs = async () => {
      if (cancelled || !getStoredJwt()) return;
      try {
        const { ticket } = await api.issueWsTicket();
        const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
        const ws = new WebSocket(
          `${proto}//${window.location.host}/ws/dashboard?ticket=${encodeURIComponent(ticket)}`
        );
        wsRef.current = ws;
        ws.onopen = () => setWsConnected(true);
        ws.onclose = () => {
          setWsConnected(false);
          if (!cancelled && getStoredJwt()) {
            reconnectTimer = window.setTimeout(() => void connectWs(), 4000);
          }
        };
        ws.onmessage = () => {
          void loadOverview();
        };
      } catch {
        setWsConnected(false);
      }
    };

    void connectWs();
    return () => {
      cancelled = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      wsRef.current?.close();
    };
  }, [authed, loadOverview]);

  const handleResumeOutbound = async () => {
    try {
      await api.resumeOutbound();
      notify("Outbound sending resumed");
      await loadOverview();
    } catch (err) {
      notify(err instanceof Error ? err.message : "Failed to resume outbound", "error");
    }
  };

  const handleQuickAction = async (action: PaletteQuickAction) => {
    if (action === "discover_directories") {
      setBacklinkIntent({ openDiscoverFunnel: "directory_launchpad" });
      navigate("backlinks");
      return;
    }
    if (action === "open_needs_human") {
      setBacklinkIntent({ preset: "needs_human" });
      navigate("backlinks");
      return;
    }
    if (action === "edit_brand_kit") {
      navigate("settings?tile=brand-kit");
      return;
    }
    if (action === "verify_submitted_backlinks") {
      navigate("backlinks");
      try {
        const res = await api.listBacklinkActions({ status: "submitted", limit: 25 });
        if (res.actions.length === 0) {
          notify("No submitted backlink actions waiting for verification");
          return;
        }
        const bulkRes = await api.bulkBacklinkActions({
          action_ids: res.actions.map((a) => a.id),
          operation: "verify",
        });
        notify(`Verified ${bulkRes.processed} submitted backlink action(s)`);
        await loadOverview();
      } catch (err) {
        notify(err instanceof Error ? err.message : "Backlink verification failed", "error");
      }
      return;
    }
    if (action === "verify_pending") {
      navigate("domains");
      try {
        const res = await api.verifyProspectsBatch({ limit: 25 });
        notify(
          `Verified ${res.summary.verified} | Risky ${res.summary.risky} | Invalid ${res.summary.invalid}`
        );
        await loadOverview();
      } catch (err) {
        notify(err instanceof Error ? err.message : "Batch verification failed", "error");
      }
      return;
    }
    if (action === "seo_batch") {
      navigate("seo?subtab=audit");
      try {
        const res = await api.runSeoAudit({ limit: 5 });
        notify(`Batch SEO/GEO audit complete (${res.audited_count ?? 0} page(s))`);
      } catch (err) {
        notify(err instanceof Error ? err.message : "SEO batch audit failed", "error");
      }
      return;
    }
    if (action === "eval_goals") {
      navigate("goals");
      try {
        await api.evaluateGoals(false);
        notify("Growth goals evaluated");
      } catch (err) {
        notify(err instanceof Error ? err.message : "Goal evaluation failed", "error");
      }
    }
  };

  if (!authed) {
    return (
      <LoginView
        onSuccess={() => {
          setAuthed(true);
          void loadOverview();
        }}
      />
    );
  }

  const outboundPaused = Boolean(overview?.controls?.outbound_paused);
  const activeWorkers = Number(overview?.components?.active_workers ?? 0);
  const unhandledReplies = overview?.pending_actions.unhandled_replies ?? 0;
  const pendingBacklinkQueue =
    (overview?.pending_actions.backlink_pending_approval ?? 0) +
    (overview?.pending_actions.backlink_needs_human ?? 0);
  const pendingDrafts = overview?.pending_actions.drafts_awaiting_approval ?? 0;
  const unverifiedVault =
    (overview?.pending_actions.unverified_profiles ?? overview?.vault_summary?.unverified ?? 0) +
    (overview?.vault_summary?.needs_attention ?? 0);

  const badges: Record<string, number | undefined> = {
    inbox: unhandledReplies,
    backlinks: pendingBacklinkQueue + pendingDrafts,
    vault: unverifiedVault,
  };

  return (
    <>
      <CommandPalette
        open={cmdOpen}
        onOpenChange={setCmdOpen}
        onNavigate={navigate}
        onQuickAction={(action) => void handleQuickAction(action)}
      />

      <AppShell
        activeTab={tab}
        onSelectTab={navigate}
        badges={badges}
        wsConnected={wsConnected}
        outboundPaused={outboundPaused}
        activeWorkers={activeWorkers}
        onOpenCommandPalette={() => setCmdOpen(true)}
        onLogout={() => {
          setStoredJwt(null);
          setAuthed(false);
        }}
        banner={
          outboundPaused ? (
            <Banner
              status="error"
              container="section"
              title="Outbound Paused"
              description={overview?.controls.pause_reason || "Stopped by guardrail policy"}
              endContent={
                <Button
                  variant="destructive"
                  size="sm"
                  label="Resume Outbound"
                  onClick={() => void handleResumeOutbound()}
                />
              }
            />
          ) : undefined
        }
      >
        {tab === "dashboard" && (
          <OverviewView
            overview={overview}
            verifierStatus={verifierStatus}
            onNavigate={navigate}
            onRefresh={() => void loadOverview()}
            onNotify={notify}
          />
        )}

        {tab === "domains" && (
          <DomainsView
            onNotify={notify}
            onNavigate={navigate}
            initialDomainId={domainIntentId}
            onClearInitialDomainId={() => setDomainIntentId(null)}
            onOpenSeoAudit={(url) => {
              setSeoAuditUrl(url);
              navigate("seo?subtab=audit");
            }}
            onOpenLiveBrowser={(url, actionId) => {
              setLiveBrowserIntent({ url, actionId, autoTakeControl: true });
              navigate("backlinks?subtab=live_browser");
            }}
            onOpenMailboxCompose={(email) => {
              setComposeToEmail(email);
              navigate("inbox?subtab=mailbox");
            }}
          />
        )}

        {tab === "inbox" && (
          <InboxView
            initialSubtab={inboxSubtab}
            initialThread={mailboxTarget}
            onClearInitialThread={() => setMailboxTarget(null)}
            initialComposeTo={composeToEmail}
            onClearComposeTo={() => setComposeToEmail(null)}
            unhandledRepliesCount={unhandledReplies}
            onNavigate={navigate}
            onNotify={notify}
          />
        )}

        {tab === "backlinks" && (
          <BacklinkStudioView
            initialSubtab={backlinksSubtab}
            backlinkIntent={backlinkIntent}
            onClearBacklinkIntent={() => setBacklinkIntent(null)}
            liveBrowserIntent={liveBrowserIntent}
            onClearLiveBrowserIntent={() => setLiveBrowserIntent(null)}
            pendingQueueCount={pendingBacklinkQueue}
            draftsPendingCount={pendingDrafts}
            onNavigate={navigate}
            onNotify={notify}
          />
        )}

        {tab === "vault" && (
          <ProfilesVaultView
            onNotify={notify}
            onNavigate={navigate}
            onOpenLiveBrowser={(url) => {
              setLiveBrowserIntent({ url, autoTakeControl: true });
              navigate("backlinks?subtab=live_browser");
            }}
            onRefresh={() => void loadOverview()}
            initialStatusFilter={vaultStatusFilter}
            onClearInitialStatus={() => setVaultStatusFilter(null)}
          />
        )}

        {tab === "seo" && (
          <SeoAnalyticsView
            initialSubtab={seoSubtab}
            initialAuditUrl={seoAuditUrl}
            onClearInitialAuditUrl={() => setSeoAuditUrl(null)}
            onOpenSeoAudit={(url) => setSeoAuditUrl(url)}
            onNavigate={navigate}
            onNotify={notify}
          />
        )}

        {tab === "goals" && (
          <GoalsCodeView
            initialSubtab={goalsSubtab}
            onNavigate={navigate}
            onNotify={notify}
          />
        )}

        {tab === "settings" && (
          <SettingsView
            initialTile={settingsTile}
            onClearInitialTile={() => setSettingsTile(null)}
            overview={overview}
            verifierStatus={verifierStatus}
            onRefreshOverview={() => void loadOverview()}
            onNavigate={navigate}
            onNotify={notify}
          />
        )}
      </AppShell>
    </>
  );
}

export function App() {
  return (
    <ThemeProvider>
      <ToastViewport position="bottomEnd" maxVisible={5}>
        <DashboardApp />
      </ToastViewport>
    </ThemeProvider>
  );
}

export default App;
