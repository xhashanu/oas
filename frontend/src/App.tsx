import { useCallback, useEffect, useRef, useState } from "react";
import { LogOut, RefreshCw, ShieldAlert } from "lucide-react";
import {
  api,
  getStoredJwt,
  OverviewResponse,
  registerUnauthorizedHandler,
  setStoredJwt,
} from "./api/client";
import { DraftsView } from "./views/DraftsView";
import { JobsView } from "./views/JobsView";
import { LoginView } from "./views/LoginView";
import { MailboxView } from "./views/MailboxView";
import { OverviewView } from "./views/OverviewView";
import { ProspectsView } from "./views/ProspectsView";
import { QueriesSuppressionView } from "./views/QueriesSuppressionView";
import { RepliesView } from "./views/RepliesView";
import { SettingsView } from "./views/SettingsView";
import { WorkspacesView } from "./views/WorkspacesView";

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "mailbox", label: "Mailbox" },
  { id: "drafts", label: "Drafts" },
  { id: "prospects", label: "Prospects" },
  { id: "replies", label: "Replies" },
  { id: "queries", label: "Queries & Suppression" },
  { id: "jobs", label: "Jobs" },
  { id: "workspaces", label: "Workspaces & Agents" },
  { id: "settings", label: "Settings & Audit" },
] as const;

type TabId = (typeof TABS)[number]["id"];

function readInitialTab(): TabId {
  const hash = window.location.hash.replace(/^#\/?/, "").split("?")[0];
  const matched = TABS.find((t) => t.id === hash);
  return matched ? matched.id : "overview";
}

export function App() {
  const [authed, setAuthed] = useState<boolean>(() => Boolean(getStoredJwt()));
  const [tab, setTab] = useState<TabId>(readInitialTab);
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [toast, setToast] = useState<{ msg: string; kind: "info" | "error" } | null>(null);
  const [mailboxTarget, setMailboxTarget] = useState<{ accountId?: number; threadId?: string } | null>(null);
  const wsRef = useRef<WebSocket | null>(null);

  const notify = useCallback((msg: string, kind: "info" | "error" = "info") => {
    setToast({ msg, kind });
    setTimeout(() => {
      setToast((prev) => (prev?.msg === msg ? null : prev));
    }, 5000);
  }, []);

  const navigate = useCallback((next: string) => {
    const valid = TABS.find((t) => t.id === next)?.id ?? "overview";
    setTab(valid);
    window.location.hash = `#/${valid}`;
  }, []);

  const loadOverview = useCallback(async () => {
    if (!getStoredJwt()) return;
    try {
      setOverview(await api.getOverview(7));
    } catch {
      // Handled by 401 listener or notification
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
      try {
        const { ticket } = await api.issueWsTicket();
        if (cancelled) return;
        const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
        const ws = new WebSocket(`${proto}//${window.location.host}/ws/dashboard?ticket=${encodeURIComponent(ticket)}`);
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

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col">
      <header className="bg-white border-b border-slate-200 sticky top-0 z-30">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-14 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <span className="font-bold text-slate-900">OAS v2.0</span>
            <span className="text-xs px-2 py-0.5 rounded bg-slate-100 text-slate-600 font-mono">
              Execution Plane
            </span>
            <span
              title={wsConnected ? "WebSocket Live" : "WebSocket Disconnected"}
              className={`w-2.5 h-2.5 rounded-full ${wsConnected ? "bg-emerald-500" : "bg-rose-500"}`}
            />
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => void loadOverview()}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 text-xs hover:bg-slate-50"
            >
              <RefreshCw className="w-3.5 h-3.5" /> Refresh
            </button>
            <button
              onClick={() => {
                setStoredJwt(null);
                setAuthed(false);
              }}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs text-slate-600 hover:bg-slate-100"
            >
              <LogOut className="w-3.5 h-3.5" /> Sign out
            </button>
          </div>
        </div>
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 flex gap-1 overflow-x-auto border-t border-slate-100">
          {TABS.map((t) => (
            <button
              key={t.id}
              onClick={() => navigate(t.id)}
              className={`px-3.5 py-2.5 text-xs font-medium whitespace-nowrap border-b-2 transition ${
                tab === t.id
                  ? "border-indigo-600 text-indigo-600"
                  : "border-transparent text-slate-600 hover:text-slate-900"
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
      </header>

      <main className="max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-6 space-y-4">
        {overview?.controls.outbound_paused && (
          <div className="bg-rose-50 border border-rose-200 rounded-xl px-4 py-3 flex items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-xs text-rose-800">
              <ShieldAlert className="w-4 h-4 shrink-0" />
              <span>
                <strong>Outbound Paused:</strong> {overview.controls.pause_reason ?? "Kill-switch active"}
              </span>
            </div>
            <button
              onClick={async () => {
                await api.resumeOutbound();
                notify("Outbound resumed");
                void loadOverview();
              }}
              className="px-3 py-1 rounded bg-rose-700 text-white text-xs font-medium"
            >
              Resume
            </button>
          </div>
        )}

        {toast && (
          <div
            className={`px-4 py-2.5 rounded-xl border text-xs font-medium ${
              toast.kind === "error"
                ? "bg-rose-50 border-rose-200 text-rose-800"
                : "bg-emerald-50 border-emerald-200 text-emerald-800"
            }`}
          >
            {toast.msg}
          </div>
        )}

        {tab === "overview" && (
          <OverviewView
            overview={overview}
            onNavigate={navigate}
            onRefresh={() => void loadOverview()}
            onNotify={notify}
          />
        )}
        {tab === "mailbox" && (
          <MailboxView
            onNotify={notify}
            onNavigate={navigate}
            initialThread={mailboxTarget}
            onClearInitialThread={() => setMailboxTarget(null)}
          />
        )}
        {tab === "drafts" && <DraftsView onNotify={notify} />}
        {tab === "prospects" && <ProspectsView onNotify={notify} onNavigate={navigate} />}
        {tab === "replies" && (
          <RepliesView
            onNotify={notify}
            onOpenMailboxThread={(accountId, threadId) => {
              setMailboxTarget({ accountId, threadId });
              navigate("mailbox");
            }}
          />
        )}
        {tab === "queries" && <QueriesSuppressionView onNotify={notify} />}
        {tab === "jobs" && <JobsView onNotify={notify} />}
        {tab === "workspaces" && <WorkspacesView onNotify={notify} />}
        {tab === "settings" && <SettingsView onNotify={notify} />}
      </main>
    </div>
  );
}
export default App;
