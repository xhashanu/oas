import React, { useEffect, useState } from "react";
import { RefreshCw, Link2, CheckCircle2, Trash2 } from "lucide-react";
import { AccountRole, api, AuditItem, WarmupPhase, WorkspaceAccount } from "../api/client";
import { Card, formatTime, StatusBadge } from "../components/ui";

export function WorkspacesView({
  onNotify,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [workspaces, setWorkspaces] = useState<WorkspaceAccount[]>([]);
  const [agentAudit, setAgentAudit] = useState<AuditItem[]>([]);
  const [showCreate, setShowCreate] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);
  const [form, setForm] = useState<{
    label: string;
    email_address: string;
    from_name: string;
    account_role: AccountRole;
    is_trial_account: boolean;
  }>({
    label: "outreach-primary",
    email_address: "",
    from_name: "Ashanul",
    account_role: "outreach",
    is_trial_account: false,
  });

  const load = async () => {
    try {
      const [wRes, aRes] = await Promise.all([api.listWorkspaces(), api.listAudit("agent:mcp")]);
      setWorkspaces(wRes.workspaces);
      setAgentAudit(aRes.items);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load workspaces", "error");
    }
  };

  useEffect(() => {
    void load();
    const hash = window.location.hash;
    if (hash.includes("connected=")) {
      onNotify("Google Workspace OAuth connected and stored in Fernet vault!");
    } else if (hash.includes("oauth_error=")) {
      const msg = decodeURIComponent(hash.split("oauth_error=")[1] ?? "OAuth failed");
      onNotify(`OAuth error: ${msg}`, "error");
    }
  }, []);

  const openCreateForm = () => {
    setForm((prev) => ({
      ...prev,
      label: workspaces.length === 0 ? "outreach-primary" : `gmail-${workspaces.length + 1}`,
      email_address: "",
    }));
    setShowCreate((v) => !v);
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const created = await api.createOAuthWorkspace(form);
      setShowCreate(false);
      setForm((prev) => ({
        ...prev,
        label: `gmail-${workspaces.length + 2}`,
        email_address: "",
      }));
      onNotify(`Account '${created.label}' added. Click 'Connect Google Workspace' to sign in.`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to create workspace", "error");
    }
  };

  const handleDelete = async (ws: WorkspaceAccount) => {
    try {
      await api.deleteWorkspace(ws.id);
      setConfirmDeleteId(null);
      onNotify(`Removed Gmail / Workspace account '${ws.label}' (${ws.email_address})`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to remove account", "error");
    }
  };

  const handleConnectOAuth = async (id: number) => {
    try {
      const { authorize_url } = await api.getOAuthAuthorizeUrl(id);
      window.location.href = authorize_url;
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "OAuth start failed", "error");
    }
  };

  const handleTest = async (id: number) => {
    try {
      const res = await api.testWorkspace(id);
      onNotify(`Verified ${res.email_address} (historyId ${res.history_id})`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Test connection failed", "error");
    }
  };

  const handleSync = async (id: number) => {
    try {
      const res = await api.syncWorkspace(id);
      onNotify(`Synced inbox: ${res.processed} new, ${res.auto_suppressed} opt-outs, ${res.bounces} bounces`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Inbox sync failed", "error");
    }
  };

  const handlePhaseChange = async (id: number, phase: WarmupPhase) => {
    try {
      await api.updateWorkspace(id, { warmup_phase: phase });
      onNotify(`Updated warmup phase to ${phase}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Update failed", "error");
    }
  };

  return (
    <div className="space-y-6">
      <Card
        title="Connected Gmail & Google Workspace Accounts"
        subtitle="Add multiple Gmail / Workspace accounts independently. Tokens are encrypted via Fernet (OAS_VAULT_KEY) and Hermes never sees raw secrets."
        actions={
          <button
            onClick={openCreateForm}
            className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium"
          >
            + Add Gmail / Workspace Account
          </button>
        }
      >
        {showCreate && (
          <form onSubmit={handleCreate} className="mb-6 p-4 rounded-xl bg-slate-50 border border-slate-200 grid grid-cols-1 sm:grid-cols-2 gap-3">
            <input
              required
              placeholder="Unique label (e.g. outreach-1, gmail-sales)"
              value={form.label}
              onChange={(e) => setForm({ ...form, label: e.target.value })}
              className="px-3 py-2 border border-slate-300 rounded-lg text-xs bg-white"
            />
            <input
              required
              type="email"
              placeholder="Gmail or Google Workspace email"
              value={form.email_address}
              onChange={(e) => setForm({ ...form, email_address: e.target.value })}
              className="px-3 py-2 border border-slate-300 rounded-lg text-xs bg-white"
            />
            <input
              required
              placeholder="Sender display name (RFC 5322)"
              value={form.from_name}
              onChange={(e) => setForm({ ...form, from_name: e.target.value })}
              className="px-3 py-2 border border-slate-300 rounded-lg text-xs bg-white"
            />
            <select
              value={form.account_role}
              onChange={(e) => setForm({ ...form, account_role: e.target.value as AccountRole })}
              className="px-3 py-2 border border-slate-300 rounded-lg text-xs bg-white"
            >
              <option value="outreach">outreach (Gmail Send/Sync only)</option>
              <option value="workspace_ops">workspace_ops (Drive/Calendar/Sheets/Gmail Read — NO Outreach)</option>
              <option value="both">both (Full Workspace + Outreach)</option>
            </select>
            <label className="flex items-center gap-2 text-xs text-slate-700">
              <input
                type="checkbox"
                checked={form.is_trial_account}
                onChange={(e) => setForm({ ...form, is_trial_account: e.target.checked })}
              />
              Google Workspace Trial Account (500/day hard ceiling)
            </label>
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setShowCreate(false)} className="px-3 py-1.5 text-xs border rounded-lg bg-white">
                Cancel
              </button>
              <button type="submit" className="px-3 py-1.5 text-xs rounded-lg bg-indigo-600 text-white font-medium">
                Save Slot
              </button>
            </div>
          </form>
        )}

        <div className="space-y-4">
          {workspaces.map((ws) => {
            const pct = ws.daily_cap > 0 ? Math.min(100, (ws.sent_last_24h / ws.daily_cap) * 100) : 0;
            return (
              <div key={ws.id} className="p-4 rounded-xl border border-slate-200 space-y-3">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-sm text-slate-900">{ws.label}</span>
                      <StatusBadge value={ws.status} />
                      <span className="px-2 py-0.5 rounded bg-slate-100 border border-slate-200 text-xs font-mono">
                        role: {ws.account_role}
                      </span>
                      <span className="px-2 py-0.5 rounded bg-slate-100 border border-slate-200 text-xs font-mono">
                        {ws.auth_type}
                      </span>
                    </div>
                    <p className="text-xs text-slate-600 mt-1">
                      {ws.from_name} &lt;{ws.email_address}&gt; · Last sync: {formatTime(ws.last_synced_at)}
                    </p>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      onClick={() => void handleConnectOAuth(ws.id)}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium"
                    >
                      <Link2 className="w-3.5 h-3.5" /> Connect Google Workspace
                    </button>
                    <button
                      onClick={() => void handleTest(ws.id)}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" /> Test
                    </button>
                    <button
                      onClick={() => void handleSync(ws.id)}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-300 bg-white text-xs"
                    >
                      <RefreshCw className="w-3.5 h-3.5" /> Sync Inbox
                    </button>
                    {confirmDeleteId === ws.id ? (
                      <div className="inline-flex items-center gap-1.5">
                        <button
                          onClick={() => void handleDelete(ws)}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-xs font-medium"
                        >
                          Confirm Remove
                        </button>
                        <button
                          onClick={() => setConfirmDeleteId(null)}
                          className="px-2 py-1.5 rounded-lg border border-slate-300 bg-white text-xs"
                        >
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <button
                        onClick={() => setConfirmDeleteId(ws.id)}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-rose-200 bg-rose-50 hover:bg-rose-100 text-rose-700 text-xs"
                      >
                        <Trash2 className="w-3.5 h-3.5" /> Remove
                      </button>
                    )}
                  </div>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-1">
                  <div>
                    <div className="flex justify-between text-xs mb-1">
                      <span className="text-slate-600">Rolling 24h Cold Outreach Cap</span>
                      <span className="font-mono font-medium">
                        {ws.sent_last_24h} / {ws.daily_cap}
                      </span>
                    </div>
                    <div className="h-2 rounded-full bg-slate-100 overflow-hidden">
                      <div className="h-full bg-indigo-600 rounded-full" style={{ width: `${pct}%` }} />
                    </div>
                  </div>
                  <div className="flex items-center justify-between text-xs">
                    <span className="text-slate-600">Warmup Phase:</span>
                    <select
                      value={ws.warmup_phase}
                      onChange={(e) => void handlePhaseChange(ws.id, e.target.value as WarmupPhase)}
                      className="px-2.5 py-1 border border-slate-300 rounded bg-white text-xs"
                    >
                      <option value="week_1">week_1 (10 / 24h)</option>
                      <option value="week_2">week_2 (25 / 24h)</option>
                      <option value="week_3_plus">week_3_plus (50 / 24h)</option>
                    </select>
                  </div>
                </div>

                <div className="flex flex-wrap gap-1.5">
                  {ws.scopes.map((sc) => (
                    <span
                      key={sc}
                      className="text-[11px] font-mono px-2 py-0.5 rounded bg-slate-50 border border-slate-200 text-slate-600"
                    >
                      {sc.replace("https://www.googleapis.com/auth/", "")}
                    </span>
                  ))}
                </div>
              </div>
            );
          })}
          {workspaces.length === 0 && (
            <p className="text-sm text-slate-500">No Workspace accounts registered yet.</p>
          )}
        </div>
      </Card>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <Card title="Hermes Agent Activity (MCP Audit Stream)" subtitle="Recent tool calls from OAS_AGENT_KEY">
          <div className="space-y-2 max-h-72 overflow-y-auto">
            {agentAudit.map((item) => (
              <div key={item.id} className="text-xs p-2.5 rounded-lg bg-slate-50 border border-slate-200">
                <div className="flex justify-between">
                  <span className="font-semibold text-slate-800">{item.action}</span>
                  <span className="text-slate-500">{formatTime(item.created_at)}</span>
                </div>
                <p className="text-slate-600 font-mono mt-0.5">
                  {item.entity_type} #{item.entity_id} · corr:{item.correlation_id}
                </p>
              </div>
            ))}
            {agentAudit.length === 0 && (
              <p className="text-xs text-slate-500">No Hermes agent activity logged yet.</p>
            )}
          </div>
        </Card>

        <Card title="Google Cloud & Workspace Setup Checklist">
          <ol className="list-decimal list-inside space-y-2 text-xs text-slate-700">
            <li>
              In <strong>console.cloud.google.com</strong>, enable Gmail, Drive, Calendar, and Sheets APIs.
            </li>
            <li>
              Set OAuth Consent Screen User Type to <strong>Internal</strong> (bypasses CASA verification).
            </li>
            <li>
              Create Web Application OAuth Client with Redirect URI:{" "}
              <code className="bg-slate-100 px-1 py-0.5 rounded">
                {window.location.origin}/api/v1/workspaces/oauth/callback
              </code>
            </li>
            <li>
              In <strong>admin.google.com</strong>, enable <strong>2048-bit DKIM</strong> and verify SPF/DMARC DNS records.
            </li>
            <li>
              Rotate <code>OAS_AGENT_KEY</code> anytime in <code>.env</code> via <code>oas db keygen</code> and restart <code>oas-mcp</code>.
            </li>
          </ol>
        </Card>
      </div>
    </div>
  );
}
