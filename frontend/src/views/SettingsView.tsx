import React, { useEffect, useState } from "react";
import { api, AuditItem, RuntimeConfig } from "../api/client";
import { Card, formatTime } from "../components/ui";

export function SettingsView({
  onNotify,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [cfg, setCfg] = useState<RuntimeConfig | null>(null);
  const [audit, setAudit] = useState<AuditItem[]>([]);

  const load = async () => {
    try {
      const [cRes, aRes] = await Promise.all([api.getConfig(), api.listAudit()]);
      setCfg(cRes);
      setAudit(aRes.items);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load settings", "error");
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!cfg) return;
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
      });
      setCfg(updated);
      onNotify(`Saved RuntimeConfig v${updated.version}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Save failed", "error");
    }
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
      <Card
        title="Dynamic Guardrail Policy Config"
        subtitle={cfg ? `Version ${cfg.version} · Shared across API, MCP & Workers` : ""}
      >
        {cfg ? (
          <form onSubmit={handleSave} className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
            <label className="space-y-1">
              <span className="text-slate-600">Autonomy Tier</span>
              <select
                value={cfg.autonomy_tier}
                onChange={(e) => setCfg({ ...cfg, autonomy_tier: e.target.value as RuntimeConfig["autonomy_tier"] })}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg bg-white"
              >
                <option value="tier1">tier1</option>
                <option value="tier2">tier2</option>
                <option value="tier3">tier3</option>
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-slate-600">Daily Draft Cap</span>
              <input
                type="number"
                value={cfg.daily_draft_cap}
                onChange={(e) => setCfg({ ...cfg, daily_draft_cap: Number(e.target.value) })}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-600">Max Pages / PR</span>
              <input
                type="number"
                value={cfg.max_pages_per_pr}
                onChange={(e) => setCfg({ ...cfg, max_pages_per_pr: Number(e.target.value) })}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-600">Domain Cooldown (days)</span>
              <input
                type="number"
                value={cfg.domain_cooldown_days}
                onChange={(e) => setCfg({ ...cfg, domain_cooldown_days: Number(e.target.value) })}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-600">Max Contacts / Domain</span>
              <input
                type="number"
                value={cfg.max_contacts_per_domain}
                onChange={(e) => setCfg({ ...cfg, max_contacts_per_domain: Number(e.target.value) })}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-600">Bounce Breaker (%)</span>
              <input
                type="number"
                step="0.1"
                value={cfg.bounce_rate_breaker_pct}
                onChange={(e) => setCfg({ ...cfg, bounce_rate_breaker_pct: Number(e.target.value) })}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-600">Min Send Gap (sec)</span>
              <input
                type="number"
                value={cfg.min_send_gap_seconds}
                onChange={(e) => setCfg({ ...cfg, min_send_gap_seconds: Number(e.target.value) })}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg"
              />
            </label>
            <label className="space-y-1">
              <span className="text-slate-600">Max Send Gap (sec)</span>
              <input
                type="number"
                value={cfg.max_send_gap_seconds}
                onChange={(e) => setCfg({ ...cfg, max_send_gap_seconds: Number(e.target.value) })}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg"
              />
            </label>
            <div className="sm:col-span-2 pt-2">
              <button
                type="submit"
                className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-medium"
              >
                Save Guardrail Config
              </button>
            </div>
          </form>
        ) : (
          <p className="text-xs text-slate-500">Loading config...</p>
        )}
      </Card>

      <Card title="Transactional Audit Log" subtitle="Immutable mutation history">
        <div className="space-y-2 max-h-[28rem] overflow-y-auto">
          {audit.map((a) => (
            <div key={a.id} className="text-xs p-2.5 rounded-lg border border-slate-200 bg-slate-50">
              <div className="flex justify-between">
                <span className="font-semibold text-slate-900">{a.action}</span>
                <span className="text-slate-500">{formatTime(a.created_at)}</span>
              </div>
              <p className="text-slate-600 font-mono mt-0.5">
                {a.actor_id} · {a.entity_type} #{a.entity_id}
              </p>
            </div>
          ))}
        </div>
      </Card>
    </div>
  );
}
