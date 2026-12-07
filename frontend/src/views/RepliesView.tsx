import { useEffect, useState } from "react";
import { api, ReplyAction, ReplyItem } from "../api/client";
import { Card, formatTime, StatusBadge } from "../components/ui";

export function RepliesView({
  onNotify,
  onOpenMailboxThread,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onOpenMailboxThread?: (accountId: number, threadId: string) => void;
}) {
  const [replies, setReplies] = useState<ReplyItem[]>([]);
  const [classification, setClassification] = useState("all");
  const [status, setStatus] = useState("all");

  const load = async () => {
    try {
      const res = await api.listReplies(classification, status);
      setReplies(res.replies);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load replies", "error");
    }
  };

  useEffect(() => {
    void load();
  }, [classification, status]);

  const act = async (replyId: number, action: ReplyAction) => {
    try {
      await api.handleReply(replyId, action);
      onNotify(`Reply #${replyId} marked '${action}'`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Action failed", "error");
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        <select
          value={classification}
          onChange={(e) => setClassification(e.target.value)}
          className="px-3 py-1.5 rounded-lg border border-slate-300 text-xs bg-white"
        >
          {["all", "unclassified", "positive", "question", "feature_request", "opt_out", "hard_bounce", "soft_bounce", "ooo"].map(
            (c) => (
              <option key={c} value={c}>
                {c}
              </option>
            )
          )}
        </select>
        <select
          value={status}
          onChange={(e) => setStatus(e.target.value)}
          className="px-3 py-1.5 rounded-lg border border-slate-300 text-xs bg-white"
        >
          {["all", "new", "triaged", "handled", "ignored"].map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
      </div>

      <div className="space-y-3">
        {replies.map((r) => (
          <Card
            key={r.id}
            title={`Reply #${r.id} from ${r.from_email}`}
            subtitle={`Domain: ${r.prospect_domain ?? "unmatched"} · Received ${formatTime(r.received_at)}`}
            actions={
              <div className="flex items-center gap-2">
                <StatusBadge value={r.classification} />
                <StatusBadge value={r.status} />
              </div>
            }
          >
            {r.original_subject && (
              <p className="text-xs text-slate-500 mb-1">
                Thread original: <span className="font-medium">{r.original_subject}</span>
              </p>
            )}
            <p className="text-sm font-medium text-slate-900 mb-2">{r.subject ?? "(no subject)"}</p>
            <pre className="text-xs bg-slate-50 border border-slate-200 rounded-lg p-3 whitespace-pre-wrap mb-3">
              {r.body_text}
            </pre>
            {r.status !== "handled" ? (
              <div className="flex flex-wrap gap-2">
                <button
                  onClick={() => act(r.id, "log_win")}
                  className="px-3 py-1.5 rounded-lg bg-emerald-600 text-white text-xs font-medium"
                >
                  Log Win
                </button>
                <button
                  onClick={() => act(r.id, "suppress")}
                  className="px-3 py-1.5 rounded-lg bg-rose-600 text-white text-xs font-medium"
                >
                  Suppress
                </button>
                <button
                  onClick={() => act(r.id, "invoke_updater")}
                  className="px-3 py-1.5 rounded-lg bg-indigo-600 text-white text-xs font-medium"
                >
                  Invoke Updater
                </button>
                <button
                  onClick={() => act(r.id, "draft_human_reply")}
                  className="px-3 py-1.5 rounded-lg bg-slate-800 text-white text-xs font-medium"
                >
                  Human Reply
                </button>
                <button
                  onClick={() => act(r.id, "ignore")}
                  className="px-3 py-1.5 rounded-lg border border-slate-300 bg-white text-slate-700 text-xs font-medium"
                >
                  Ignore
                </button>
                {r.workspace_account_id && r.gmail_thread_id && onOpenMailboxThread && (
                  <button
                    onClick={() =>
                      onOpenMailboxThread(Number(r.workspace_account_id), String(r.gmail_thread_id))
                    }
                    className="px-3 py-1.5 rounded-lg border border-indigo-200 bg-indigo-50 text-indigo-700 text-xs font-medium"
                  >
                    View Thread in Mailbox
                  </button>
                )}
              </div>
            ) : (
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-emerald-700">
                  Handled ({r.action_taken ?? "done"}) by {r.handled_by} at {formatTime(r.handled_at)}
                </p>
                {r.workspace_account_id && r.gmail_thread_id && onOpenMailboxThread && (
                  <button
                    onClick={() =>
                      onOpenMailboxThread(Number(r.workspace_account_id), String(r.gmail_thread_id))
                    }
                    className="px-2.5 py-1 rounded border border-indigo-200 bg-indigo-50 text-indigo-700 text-xs font-medium"
                  >
                    View Thread in Mailbox
                  </button>
                )}
              </div>
            )}
          </Card>
        ))}
        {replies.length === 0 && (
          <Card>
            <p className="text-sm text-slate-500">No replies found.</p>
          </Card>
        )}
      </div>
    </div>
  );
}
