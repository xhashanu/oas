import { useEffect, useState } from "react";
import { api, JobItem } from "../api/client";
import { Card, formatTime, StatusBadge } from "../components/ui";

export function JobsView({
  onNotify,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [status, setStatus] = useState("all");
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [selectedJob, setSelectedJob] = useState<JobItem | null>(null);

  const load = async () => {
    try {
      const res = await api.listJobs(status);
      setJobs(res.jobs);
      if (selectedJob) {
        const detail = await api.getJobDetail(selectedJob.id);
        setSelectedJob(detail);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load jobs", "error");
    }
  };

  useEffect(() => {
    void load();
  }, [status]);

  const inspectJob = async (id: number) => {
    try {
      setSelectedJob(await api.getJobDetail(id));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load job logs", "error");
    }
  };

  const retry = async (id: number) => {
    try {
      await api.retryJob(id);
      onNotify(`Requeued job #${id}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Retry failed", "error");
    }
  };

  const cancel = async (id: number) => {
    try {
      await api.cancelJob(id);
      onNotify(`Cancelled job #${id}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Cancel failed", "error");
    }
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
      <div className="lg:col-span-7 space-y-4">
        <div className="flex flex-wrap gap-2">
          {["all", "queued", "running", "completed", "failed", "dead_letter", "cancelled"].map((st) => (
            <button
              key={st}
              onClick={() => setStatus(st)}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium border ${
                status === st
                  ? "bg-slate-900 text-white border-slate-900"
                  : "bg-white text-slate-600 border-slate-200"
              }`}
            >
              {st}
            </button>
          ))}
        </div>

        <Card>
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="border-b border-slate-200 text-slate-500">
                <tr>
                  <th className="py-2 pr-3">ID</th>
                  <th className="py-2 pr-3">Type</th>
                  <th className="py-2 pr-3">Status</th>
                  <th className="py-2 pr-3">Attempts</th>
                  <th className="py-2 pr-3">Scheduled</th>
                  <th className="py-2">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {jobs.map((j) => (
                  <tr
                    key={j.id}
                    onClick={() => void inspectJob(j.id)}
                    className={`cursor-pointer hover:bg-slate-50 ${
                      selectedJob?.id === j.id ? "bg-indigo-50/50" : ""
                    }`}
                  >
                    <td className="py-2 pr-3 font-mono">#{j.id}</td>
                    <td className="py-2 pr-3 font-medium">{j.job_type}</td>
                    <td className="py-2 pr-3"><StatusBadge value={j.status} /></td>
                    <td className="py-2 pr-3 font-mono">{j.attempts}/{j.max_attempts}</td>
                    <td className="py-2 pr-3 text-slate-500">{formatTime(j.scheduled_at)}</td>
                    <td className="py-2 flex gap-1.5" onClick={(e) => e.stopPropagation()}>
                      {j.status === "queued" && (
                        <button
                          onClick={() => void cancel(j.id)}
                          className="px-2 py-0.5 rounded bg-rose-100 text-rose-800 text-xs"
                        >
                          Cancel
                        </button>
                      )}
                      {["failed", "dead_letter", "cancelled"].includes(j.status) && (
                        <button
                          onClick={() => void retry(j.id)}
                          className="px-2 py-0.5 rounded bg-indigo-100 text-indigo-800 text-xs"
                        >
                          Retry
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
                {jobs.length === 0 && (
                  <tr>
                    <td colSpan={6} className="py-6 text-center text-slate-500">
                      No jobs found.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </Card>
      </div>

      <div className="lg:col-span-5">
        <Card title={selectedJob ? `Job #${selectedJob.id} Logs` : "Job Inspector"}>
          {selectedJob ? (
            <div className="space-y-3">
              <div className="text-xs space-y-1 bg-slate-50 p-3 rounded-lg border border-slate-200">
                <p><strong>Type:</strong> {selectedJob.job_type}</p>
                <p><strong>Claimed by:</strong> {selectedJob.claimed_by ?? "-"}</p>
                {selectedJob.error_message && (
                  <p className="text-rose-700"><strong>Error:</strong> {selectedJob.error_message}</p>
                )}
                {selectedJob.result_json && (
                  <pre className="mt-2 text-xs bg-white p-2 rounded border border-slate-200 overflow-x-auto">
                    {selectedJob.result_json}
                  </pre>
                )}
              </div>
              <div className="space-y-1.5 max-h-80 overflow-y-auto">
                {(selectedJob.logs ?? []).map((log) => (
                  <div key={log.id} className="text-xs font-mono bg-slate-900 text-slate-100 p-2 rounded">
                    <span className="text-slate-400">[{formatTime(log.created_at)}]</span>{" "}
                    <span className="text-emerald-400">{log.level}</span> {log.message}
                  </div>
                ))}
                {(selectedJob.logs ?? []).length === 0 && (
                  <p className="text-xs text-slate-500">No logs recorded for this job.</p>
                )}
              </div>
            </div>
          ) : (
            <p className="text-sm text-slate-500">Click any job row to view logs and execution details.</p>
          )}
        </Card>
      </div>
    </div>
  );
}
