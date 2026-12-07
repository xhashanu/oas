import { useEffect, useState } from "react";
import { PauseCircle, PlayCircle, ArrowRight } from "lucide-react";
import { api, OverviewResponse } from "../api/client";
import { Card, StatusBadge } from "../components/ui";

export function OverviewView({
  overview,
  onNavigate,
  onRefresh,
  onNotify,
}: {
  overview: OverviewResponse | null;
  onNavigate: (tab: string) => void;
  onRefresh: () => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [reportMd, setReportMd] = useState<string | null>(null);
  const [loadingReport, setLoadingReport] = useState(false);

  useEffect(() => {
    setReportMd(null);
  }, [overview]);

  if (!overview) {
    return <div className="text-sm text-slate-500">Loading overview...</div>;
  }

  const { current, pending_actions, controls, components, workspaces } = overview;

  const togglePause = async () => {
    try {
      if (controls.outbound_paused) {
        await api.resumeOutbound();
        onNotify("Outbound sending resumed");
      } else {
        await api.pauseOutbound("Paused from Overview dashboard");
        onNotify("Outbound sending paused");
      }
      onRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Toggle failed", "error");
    }
  };

  const loadWeekly = async () => {
    setLoadingReport(true);
    try {
      const res = await api.getWeeklyReport();
      setReportMd(res.markdown);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Report failed", "error");
    } finally {
      setLoadingReport(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* KPI Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-6 gap-4">
        {[
          { label: "Drafts (7d)", val: current.drafts_created },
          { label: "Sent (7d)", val: current.emails_sent },
          { label: "Replies (7d)", val: current.replies_received },
          { label: "Links Won (7d)", val: current.links_won },
          { label: "Bounce Rate", val: `${(current.bounce_rate * 100).toFixed(2)}%` },
          { label: "Opt-outs (7d)", val: current.opt_outs },
        ].map((kpi) => (
          <div key={kpi.label} className="bg-white rounded-xl border border-slate-200 p-4 shadow-xs">
            <p className="text-xs font-medium text-slate-500">{kpi.label}</p>
            <p className="text-2xl font-bold text-slate-900 mt-1">{kpi.val}</p>
          </div>
        ))}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <Card
          title="Pending Owner Actions"
          actions={
            <button
              onClick={togglePause}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium text-white ${
                controls.outbound_paused
                  ? "bg-emerald-600 hover:bg-emerald-700"
                  : "bg-rose-600 hover:bg-rose-700"
              }`}
            >
              {controls.outbound_paused ? (
                <>
                  <PlayCircle className="w-4 h-4" /> Resume Outbound
                </>
              ) : (
                <>
                  <PauseCircle className="w-4 h-4" /> Pause Outbound
                </>
              )}
            </button>
          }
        >
          <div className="space-y-3">
            <button
              onClick={() => onNavigate("drafts")}
              className="w-full flex items-center justify-between p-3 rounded-lg bg-amber-50 border border-amber-200 hover:bg-amber-100 text-left"
            >
              <div>
                <p className="text-sm font-medium text-slate-900">Drafts Awaiting Approval</p>
                <p className="text-xs text-slate-600">{pending_actions.drafts_awaiting_approval} pending</p>
              </div>
              <ArrowRight className="w-4 h-4 text-slate-500" />
            </button>
            <button
              onClick={() => onNavigate("replies")}
              className="w-full flex items-center justify-between p-3 rounded-lg bg-sky-50 border border-sky-200 hover:bg-sky-100 text-left"
            >
              <div>
                <p className="text-sm font-medium text-slate-900">Unhandled Replies</p>
                <p className="text-xs text-slate-600">{pending_actions.unhandled_replies} awaiting triage</p>
              </div>
              <ArrowRight className="w-4 h-4 text-slate-500" />
            </button>
          </div>
        </Card>

        <Card title="Workspace Rolling 24h Quotas" subtitle="Google Workspace mailbox caps">
          {workspaces.length === 0 ? (
            <div className="text-sm text-slate-500">
              No Workspace accounts connected yet.{" "}
              <button className="text-indigo-600 underline" onClick={() => onNavigate("workspaces")}>
                Connect Workspace
              </button>
            </div>
          ) : (
            <div className="space-y-3">
              {workspaces.map((ws) => {
                const pct = ws.daily_cap > 0 ? Math.min(100, (ws.sent_last_24h / ws.daily_cap) * 100) : 0;
                return (
                  <div key={ws.label} className="space-y-1">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-medium text-slate-800">
                        {ws.label} <span className="text-slate-400">({ws.account_role})</span>
                      </span>
                      <span className="text-slate-600">
                        {ws.sent_last_24h} / {ws.daily_cap}
                      </span>
                    </div>
                    <div className="h-2 rounded-full bg-slate-100 overflow-hidden">
                      <div className="h-full bg-indigo-600 rounded-full" style={{ width: `${pct}%` }} />
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </Card>

        <Card title="Runtime Component Probes" subtitle={`Autonomy tier: ${controls.autonomy_tier}`}>
          <dl className="space-y-2 text-xs">
            <div className="flex justify-between py-1 border-b border-slate-100">
              <dt className="text-slate-500">Primary DB</dt>
              <dd><StatusBadge value={String(components.primary_db === "ok" ? "active" : "failed")} /></dd>
            </div>
            <div className="flex justify-between py-1 border-b border-slate-100">
              <dt className="text-slate-500">Redis</dt>
              <dd className="font-mono text-slate-800">{String(components.redis)}</dd>
            </div>
            <div className="flex justify-between py-1 border-b border-slate-100">
              <dt className="text-slate-500">Active Workers</dt>
              <dd className="font-mono text-slate-800">{String(components.active_workers)}</dd>
            </div>
            <div className="flex justify-between py-1">
              <dt className="text-slate-500">Telegram Alerts</dt>
              <dd className="font-mono text-slate-800">{String(components.telegram_alerts)}</dd>
            </div>
          </dl>
        </Card>
      </div>

      <Card
        title="Weekly Growth Brief"
        actions={
          <button
            onClick={loadWeekly}
            disabled={loadingReport}
            className="px-3 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium"
          >
            {loadingReport ? "Generating..." : "Generate Brief"}
          </button>
        }
      >
        {reportMd ? (
          <pre className="text-xs bg-slate-50 border border-slate-200 rounded-lg p-4 whitespace-pre-wrap overflow-x-auto">
            {reportMd}
          </pre>
        ) : (
          <p className="text-xs text-slate-500">Click "Generate Brief" to build the latest funnel + catalog summary.</p>
        )}
      </Card>
    </div>
  );
}
