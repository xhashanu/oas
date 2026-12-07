import React, { useEffect, useState } from "react";
import { Plus } from "lucide-react";
import { api, Prospect } from "../api/client";
import { Card, formatTime, StatusBadge } from "../components/ui";

export function ProspectsView({
  onNotify,
  onNavigate,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
}) {
  const [prospects, setProspects] = useState<Prospect[]>([]);
  const [status, setStatus] = useState("all");
  const [domain, setDomain] = useState("");
  const [showModal, setShowModal] = useState(false);
  const [form, setForm] = useState({
    target_url: "",
    contact_email: "",
    contact_name: "",
    broken_url: "",
    suggested_tool_url: "",
  });

  const load = async () => {
    try {
      const res = await api.listProspects({ status, domain: domain || undefined, limit: 100 });
      setProspects(res.prospects);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load prospects", "error");
    }
  };

  useEffect(() => {
    void load();
  }, [status]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.createProspect({
        target_url: form.target_url,
        contact_email: form.contact_email || null,
        contact_name: form.contact_name || null,
        broken_url: form.broken_url || null,
        suggested_tool_url: form.suggested_tool_url || null,
      });
      setShowModal(false);
      setForm({
        target_url: "",
        contact_email: "",
        contact_name: "",
        broken_url: "",
        suggested_tool_url: "",
      });
      onNotify("Prospect created");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Create failed", "error");
    }
  };

  const handleDraft = async (prospectId: number) => {
    try {
      const d = await api.createDraft({ prospect_id: prospectId, step_number: 1 });
      onNotify(`Created Draft #${d.id}`);
      onNavigate("drafts");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Draft creation failed", "error");
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={status}
            onChange={(e) => setStatus(e.target.value)}
            className="px-3 py-1.5 rounded-lg border border-slate-300 text-xs bg-white"
          >
            {["all", "discovered", "needs_review", "qualified", "drafted", "contacted", "replied", "won", "suppressed"].map(
              (s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              )
            )}
          </select>
          <input
            type="text"
            placeholder="Filter domain..."
            value={domain}
            onChange={(e) => setDomain(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && void load()}
            className="px-3 py-1.5 rounded-lg border border-slate-300 text-xs bg-white"
          />
          <button
            onClick={() => void load()}
            className="px-3 py-1.5 rounded-lg border border-slate-300 bg-white text-xs font-medium"
          >
            Search
          </button>
        </div>

        <button
          onClick={() => setShowModal((v) => !v)}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium"
        >
          <Plus className="w-4 h-4" /> Add Prospect
        </button>
      </div>

      {showModal && (
        <Card title="Create Prospect">
          <form onSubmit={handleCreate} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <input
              required
              placeholder="Target page URL (https://...)"
              value={form.target_url}
              onChange={(e) => setForm({ ...form, target_url: e.target.value })}
              className="px-3 py-2 border border-slate-300 rounded-lg text-xs"
            />
            <input
              placeholder="Contact email"
              value={form.contact_email}
              onChange={(e) => setForm({ ...form, contact_email: e.target.value })}
              className="px-3 py-2 border border-slate-300 rounded-lg text-xs"
            />
            <input
              placeholder="Contact name"
              value={form.contact_name}
              onChange={(e) => setForm({ ...form, contact_name: e.target.value })}
              className="px-3 py-2 border border-slate-300 rounded-lg text-xs"
            />
            <input
              placeholder="Broken URL (optional)"
              value={form.broken_url}
              onChange={(e) => setForm({ ...form, broken_url: e.target.value })}
              className="px-3 py-2 border border-slate-300 rounded-lg text-xs"
            />
            <input
              placeholder="Suggested replacement URL"
              value={form.suggested_tool_url}
              onChange={(e) => setForm({ ...form, suggested_tool_url: e.target.value })}
              className="px-3 py-2 border border-slate-300 rounded-lg text-xs sm:col-span-2"
            />
            <div className="sm:col-span-2 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowModal(false)}
                className="px-3 py-1.5 rounded-lg border border-slate-300 text-xs"
              >
                Cancel
              </button>
              <button type="submit" className="px-3 py-1.5 rounded-lg bg-indigo-600 text-white text-xs font-medium">
                Create
              </button>
            </div>
          </form>
        </Card>
      )}

      <Card>
        <div className="overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="border-b border-slate-200 text-slate-500">
              <tr>
                <th className="py-2 pr-3">Domain</th>
                <th className="py-2 pr-3">Contact</th>
                <th className="py-2 pr-3">Confidence</th>
                <th className="py-2 pr-3">Status</th>
                <th className="py-2 pr-3">Replacement</th>
                <th className="py-2 pr-3">Created</th>
                <th className="py-2">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {prospects.map((p) => (
                <tr key={p.id} className="hover:bg-slate-50">
                  <td className="py-2.5 pr-3 font-medium text-slate-900">{p.domain}</td>
                  <td className="py-2.5 pr-3">
                    {p.contact_email ?? <span className="text-amber-700">Needs review (no email)</span>}
                  </td>
                  <td className="py-2.5 pr-3 font-mono">
                    {Math.round(p.contact_confidence * 100)}% ({p.contact_source})
                  </td>
                  <td className="py-2.5 pr-3">
                    <StatusBadge value={p.status} />
                  </td>
                  <td className="py-2.5 pr-3 max-w-xs truncate font-mono text-slate-600">
                    {p.suggested_tool_url ?? "-"}
                  </td>
                  <td className="py-2.5 pr-3 text-slate-500">{formatTime(p.created_at)}</td>
                  <td className="py-2.5">
                    <button
                      disabled={!p.contact_email || p.status === "suppressed"}
                      onClick={() => handleDraft(p.id)}
                      className="px-2.5 py-1 rounded bg-slate-900 hover:bg-slate-800 disabled:opacity-40 text-white text-xs"
                    >
                      Draft
                    </button>
                  </td>
                </tr>
              ))}
              {prospects.length === 0 && (
                <tr>
                  <td colSpan={7} className="py-6 text-center text-slate-500">
                    No prospects match this filter.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
