import { useEffect, useState } from "react";
import { api, Draft, WorkspaceAccount } from "../api/client";
import { Card, formatTime, StatusBadge } from "../components/ui";

export function DraftsView({
  onNotify,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [statusFilter, setStatusFilter] = useState("pending");
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [workspaces, setWorkspaces] = useState<WorkspaceAccount[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [editSubject, setEditSubject] = useState("");
  const [editBody, setEditBody] = useState("");
  const [rejectReason, setRejectReason] = useState("");
  const [showRejectBox, setShowRejectBox] = useState(false);
  const [batchAccount, setBatchAccount] = useState("");

  const load = async () => {
    try {
      const [dRes, wRes] = await Promise.all([api.listDrafts(statusFilter), api.listWorkspaces()]);
      setDrafts(dRes.drafts);
      const outreachAccts = wRes.workspaces.filter((w) => w.account_role !== "workspace_ops");
      setWorkspaces(outreachAccts);
      if (outreachAccts.length === 0) {
        setBatchAccount("");
      } else if (!batchAccount || !outreachAccts.some((w) => w.label === batchAccount)) {
        setBatchAccount(outreachAccts[0].label);
      }
      if (dRes.drafts.length > 0) {
        const current = dRes.drafts.find((d) => d.id === selectedId) ?? dRes.drafts[0];
        setSelectedId(current.id);
        setEditSubject(current.subject);
        setEditBody(current.body_text);
      } else {
        setSelectedId(null);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load drafts", "error");
    }
  };

  useEffect(() => {
    void load();
  }, [statusFilter]);

  const selected = drafts.find((d) => d.id === selectedId) ?? null;

  const selectDraft = (d: Draft) => {
    setSelectedId(d.id);
    setEditSubject(d.subject);
    setEditBody(d.body_text);
    setShowRejectBox(false);
  };

  const handleSave = async () => {
    if (!selected) return;
    try {
      await api.editDraft(selected.id, { subject: editSubject, body_text: editBody });
      onNotify(`Saved edits on Draft #${selected.id}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Save failed", "error");
    }
  };

  const handleApprove = async () => {
    if (!selected) return;
    try {
      await api.approveDraft(selected.id);
      onNotify(`Draft #${selected.id} approved`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Approve failed", "error");
    }
  };

  const handleReject = async () => {
    if (!selected || !rejectReason.trim()) return;
    try {
      await api.rejectDraft(selected.id, rejectReason.trim());
      setRejectReason("");
      setShowRejectBox(false);
      onNotify(`Draft #${selected.id} rejected`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Reject failed", "error");
    }
  };

  const handleSendNow = async () => {
    if (!selected) return;
    const chosen = workspaces.find((w) => w.label === batchAccount);
    try {
      await api.sendDraftNow(selected.id, chosen?.id);
      onNotify(`Draft #${selected.id} dispatched via Gmail API`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Send failed", "error");
    }
  };

  const handleEnqueueBatch = async () => {
    if (!batchAccount) return;
    try {
      const res = await api.sendBatch(batchAccount, 5);
      onNotify(`Queued ${res.enqueued} staggered send job(s) on ${batchAccount}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Batch enqueue failed", "error");
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          {["pending", "approved", "queued_send", "sent", "rejected", "failed", "all"].map((st) => (
            <button
              key={st}
              onClick={() => setStatusFilter(st)}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium border ${
                statusFilter === st
                  ? "bg-slate-900 text-white border-slate-900"
                  : "bg-white text-slate-600 border-slate-200 hover:bg-slate-100"
              }`}
            >
              {st}
            </button>
          ))}
        </div>
        {workspaces.length > 0 && (
          <div className="flex items-center gap-2">
            <select
              value={batchAccount}
              onChange={(e) => setBatchAccount(e.target.value)}
              className="px-2.5 py-1.5 rounded-lg border border-slate-300 text-xs bg-white"
            >
              {workspaces.map((w) => (
                <option key={w.id} value={w.label}>
                  {w.label} ({w.sent_last_24h}/{w.daily_cap})
                </option>
              ))}
            </select>
            <button
              onClick={handleEnqueueBatch}
              className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium"
            >
              Enqueue Staggered Batch
            </button>
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <div className="lg:col-span-4 space-y-2">
          {drafts.length === 0 ? (
            <Card>
              <p className="text-sm text-slate-500">No drafts in '{statusFilter}' state.</p>
            </Card>
          ) : (
            drafts.map((d) => (
              <button
                key={d.id}
                onClick={() => selectDraft(d)}
                className={`w-full text-left p-4 rounded-xl border transition ${
                  d.id === selectedId
                    ? "bg-indigo-50/70 border-indigo-300"
                    : "bg-white border-slate-200 hover:border-slate-300"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-slate-800">
                    #{d.id} · v{d.version} · Step {d.step_number}
                  </span>
                  <StatusBadge value={d.status} />
                </div>
                <p className="text-sm font-medium text-slate-900 mt-1 truncate">{d.subject}</p>
                <p className="text-xs text-slate-500 mt-0.5 truncate">
                  {d.contact_email ?? d.prospect_domain}
                </p>
              </button>
            ))
          )}
        </div>

        <div className="lg:col-span-8">
          {selected ? (
            <Card
              title={`Draft #${selected.id} (v${selected.version})`}
              subtitle={`Created ${formatTime(selected.created_at)} by ${selected.created_by}`}
              actions={<StatusBadge value={selected.status} />}
            >
              <div className="space-y-4">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs bg-slate-50 p-3 rounded-lg border border-slate-200">
                  <div>
                    <span className="text-slate-500">Recipient:</span>{" "}
                    <span className="font-medium">{selected.contact_email}</span>
                  </div>
                  <div>
                    <span className="text-slate-500">Sender Domain:</span>{" "}
                    <span className="font-medium">{selected.sender_domain}</span>
                  </div>
                  <div className="sm:col-span-2 truncate">
                    <span className="text-slate-500">Target Page:</span>{" "}
                    <span className="font-mono">{selected.target_url}</span>
                  </div>
                  {selected.broken_url && (
                    <div className="sm:col-span-2 truncate">
                      <span className="text-slate-500">Broken Link:</span>{" "}
                      <span className="font-mono text-rose-700">{selected.broken_url}</span>
                    </div>
                  )}
                </div>

                <div>
                  <label className="block text-xs font-medium text-slate-600 mb-1">Subject</label>
                  <input
                    type="text"
                    value={editSubject}
                    onChange={(e) => setEditSubject(e.target.value)}
                    disabled={!["pending", "approved", "failed"].includes(selected.status)}
                    className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-600 mb-1">
                    Body (RFC 8058 footer token preserved automatically)
                  </label>
                  <textarea
                    rows={10}
                    value={editBody}
                    onChange={(e) => setEditBody(e.target.value)}
                    disabled={!["pending", "approved", "failed"].includes(selected.status)}
                    className="w-full px-3 py-2 border border-slate-300 rounded-lg text-xs font-mono"
                  />
                </div>

                {selected.rejection_reason && (
                  <div className="text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded-lg p-2.5">
                    Rejection reason: {selected.rejection_reason}
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-2 pt-2">
                  {["pending", "approved", "failed"].includes(selected.status) && (
                    <button
                      onClick={handleSave}
                      className="px-3 py-1.5 rounded-lg border border-slate-300 bg-white hover:bg-slate-50 text-xs font-medium"
                    >
                      Save Edits
                    </button>
                  )}
                  {selected.status === "pending" && (
                    <>
                      <button
                        onClick={handleApprove}
                        className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium"
                      >
                        Approve
                      </button>
                      <button
                        onClick={() => setShowRejectBox((v) => !v)}
                        className="px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-xs font-medium"
                      >
                        Reject
                      </button>
                    </>
                  )}
                  {selected.status === "approved" && (
                    <button
                      onClick={handleSendNow}
                      className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium"
                    >
                      Send Now (Direct)
                    </button>
                  )}
                </div>

                {showRejectBox && (
                  <div className="flex gap-2 pt-2">
                    <input
                      type="text"
                      placeholder="Reason for rejection..."
                      value={rejectReason}
                      onChange={(e) => setRejectReason(e.target.value)}
                      className="flex-1 px-3 py-1.5 border border-slate-300 rounded-lg text-xs"
                    />
                    <button
                      onClick={handleReject}
                      className="px-3 py-1.5 rounded-lg bg-rose-700 text-white text-xs font-medium"
                    >
                      Confirm Reject
                    </button>
                  </div>
                )}
              </div>
            </Card>
          ) : (
            <Card>
              <p className="text-sm text-slate-500">Select a draft to inspect or edit.</p>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
