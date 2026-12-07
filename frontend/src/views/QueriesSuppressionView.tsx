import React, { useEffect, useState } from "react";
import { Play, Search, Trash2 } from "lucide-react";
import {
  api,
  QueryItem,
  SearchStatusResponse,
  SuppressionItem,
  TestSearchResultItem,
} from "../api/client";
import { Card, formatTime } from "../components/ui";

export function QueriesSuppressionView({
  onNotify,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [queries, setQueries] = useState<QueryItem[]>([]);
  const [suppressions, setSuppressions] = useState<SuppressionItem[]>([]);
  const [queryText, setQueryText] = useState("");
  const [supValue, setSupValue] = useState("");
  const [checkResult, setCheckResult] = useState<string | null>(null);
  const [searchStatus, setSearchStatus] = useState<SearchStatusResponse | null>(null);
  const [testQuery, setTestQuery] = useState("");
  const [testProvider, setTestProvider] = useState("");
  const [testResults, setTestResults] = useState<TestSearchResultItem[] | null>(null);
  const [usedProvider, setUsedProvider] = useState<string | null>(null);
  const [searching, setSearching] = useState(false);

  const load = async () => {
    try {
      const [qRes, sRes, stRes] = await Promise.all([
        api.listQueries(),
        api.listSuppression(),
        api.getSearchStatus(),
      ]);
      setQueries(qRes.queries);
      setSuppressions(sRes.entries);
      setSearchStatus(stRes);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load data", "error");
    }
  };

  const handleTestSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!testQuery.trim()) return;
    setSearching(true);
    try {
      const res = await api.runTestSearch({
        query: testQuery.trim(),
        limit: 10,
        provider_hint: testProvider || null,
      });
      setTestResults(res.results);
      setUsedProvider(res.provider_used);
      setSearchStatus(res.status);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Search test failed", "error");
    } finally {
      setSearching(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const addQuery = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!queryText.trim()) return;
    try {
      await api.createQuery({ query_text: queryText.trim(), category: "broken_link" });
      setQueryText("");
      onNotify("Query added");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to add query", "error");
    }
  };

  const runQuery = async (id: number) => {
    try {
      const res = await api.runQueryNow(id);
      onNotify(`Enqueued discovery_run job #${res.job.id}`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to enqueue query", "error");
    }
  };

  const addSup = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!supValue.trim()) return;
    try {
      await api.addSuppression(supValue.trim(), "manual");
      setSupValue("");
      onNotify("Added suppression entry");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to add suppression", "error");
    }
  };

  const checkSup = async () => {
    if (!supValue.trim()) return;
    try {
      const res = await api.checkSuppression(supValue.trim());
      setCheckResult(
        res.suppressed
          ? `SUPPRESSED (matches: ${res.matches.join(", ")})`
          : `CLEAR (checked chain: ${res.chain.join(" → ")})`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Check failed", "error");
    }
  };

  return (
    <div className="space-y-6">
      <Card
        title="Search Providers & Google Custom Search Quota (100/day PT)"
        subtitle={
          searchStatus
            ? `Active providers: ${searchStatus.providers.join(" -> ")} · Resets midnight America/Los_Angeles`
            : "Loading search quota..."
        }
        actions={
          searchStatus && (
            <span
              className={`px-2.5 py-1 rounded-lg border text-xs font-mono ${
                searchStatus.google_cse.enabled
                  ? searchStatus.google_cse.remaining > 0
                    ? "bg-emerald-50 border-emerald-200 text-emerald-800"
                    : "bg-amber-50 border-amber-200 text-amber-800"
                  : "bg-slate-50 border-slate-200 text-slate-600"
              }`}
            >
              Google CSE ({searchStatus.google_cse.date_pt} PT): {searchStatus.google_cse.used} /{" "}
              {searchStatus.google_cse.daily_limit} used ({searchStatus.google_cse.remaining} left)
            </span>
          )
        }
      >
        <form onSubmit={handleTestSearch} className="flex flex-wrap gap-2">
          <input
            value={testQuery}
            onChange={(e) => setTestQuery(e.target.value)}
            placeholder='Run live search test (e.g. "unit converter" site:.edu)'
            className="flex-1 min-w-[240px] px-3 py-2 border border-slate-300 rounded-lg text-xs"
          />
          <select
            value={testProvider}
            onChange={(e) => setTestProvider(e.target.value)}
            className="px-2.5 py-2 border border-slate-300 rounded-lg text-xs bg-white"
          >
            <option value="">Auto Router</option>
            {(searchStatus?.providers ?? []).map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
          <button
            type="submit"
            disabled={searching}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-slate-900 hover:bg-slate-800 disabled:opacity-50 text-white text-xs font-medium"
          >
            <Search className="w-3.5 h-3.5" /> {searching ? "Searching..." : "Test Search"}
          </button>
        </form>
        {testResults && (
          <div className="mt-4 space-y-2">
            <p className="text-xs text-slate-600">
              Provider used: <span className="font-mono font-semibold">{usedProvider ?? "none"}</span> ·{" "}
              {testResults.length} results
            </p>
            <div className="space-y-1.5 max-h-60 overflow-y-auto">
              {testResults.map((r) => (
                <div key={r.url} className="p-2.5 rounded-lg bg-slate-50 border border-slate-200 text-xs">
                  <a
                    href={r.url}
                    target="_blank"
                    rel="noreferrer"
                    className="font-semibold text-indigo-700 hover:underline"
                  >
                    {r.rank}. {r.title || r.url}
                  </a>
                  <p className="text-[11px] font-mono text-slate-500 truncate">{r.url}</p>
                  {r.snippet && <p className="text-slate-600 mt-0.5">{r.snippet}</p>}
                </div>
              ))}
            </div>
          </div>
        )}
      </Card>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
      <Card title="Discovery Query Queue" subtitle="SSRF-safe search queries run by workers">
        <form onSubmit={addQuery} className="flex gap-2 mb-4">
          <input
            value={queryText}
            onChange={(e) => setQueryText(e.target.value)}
            placeholder='e.g. intitle:"resources" "unit conversion" site:.edu'
            className="flex-1 px-3 py-2 border border-slate-300 rounded-lg text-xs"
          />
          <button type="submit" className="px-3 py-2 rounded-lg bg-indigo-600 text-white text-xs font-medium">
            Add Query
          </button>
        </form>
        <div className="space-y-2">
          {queries.map((q) => (
            <div
              key={q.id}
              className="flex items-center justify-between gap-3 p-3 rounded-lg border border-slate-200 bg-slate-50"
            >
              <div className="min-w-0">
                <p className="text-xs font-mono text-slate-900 truncate">{q.query_text}</p>
                <p className="text-xs text-slate-500 mt-0.5">
                  Runs: {q.total_runs} · Prospects: {q.prospects_found} · Last: {formatTime(q.last_run_at)}
                </p>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                <button
                  onClick={() => runQuery(q.id)}
                  title="Run Discovery Now"
                  className="p-1.5 rounded bg-slate-900 hover:bg-slate-800 text-white"
                >
                  <Play className="w-3.5 h-3.5" />
                </button>
                <button
                  onClick={async () => {
                    await api.deleteQuery(q.id);
                    await load();
                  }}
                  title="Delete Query"
                  className="p-1.5 rounded border border-slate-300 hover:bg-rose-50 text-rose-600"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          ))}
          {queries.length === 0 && <p className="text-xs text-slate-500">No queries configured.</p>}
        </div>
      </Card>

      <Card title="Suppression List" subtitle="Email & parent-domain opt-out / bounce protection">
        <form onSubmit={addSup} className="flex gap-2 mb-2">
          <input
            value={supValue}
            onChange={(e) => setSupValue(e.target.value)}
            placeholder="email@domain.edu or domain.edu"
            className="flex-1 px-3 py-2 border border-slate-300 rounded-lg text-xs"
          />
          <button
            type="button"
            onClick={checkSup}
            className="px-3 py-2 rounded-lg border border-slate-300 bg-white text-xs font-medium"
          >
            Check Chain
          </button>
          <button type="submit" className="px-3 py-2 rounded-lg bg-rose-600 text-white text-xs font-medium">
            Suppress
          </button>
        </form>
        {checkResult && (
          <div className="mb-3 text-xs px-3 py-2 rounded bg-slate-100 border border-slate-200 font-mono">
            {checkResult}
          </div>
        )}
        <div className="space-y-2 max-h-96 overflow-y-auto">
          {suppressions.map((s) => (
            <div
              key={s.id}
              className="flex items-center justify-between gap-2 p-2.5 rounded-lg border border-slate-200 text-xs"
            >
              <div>
                <span className="font-mono font-medium text-slate-900">{s.value}</span>
                <span className="ml-2 text-slate-500">
                  ({s.entry_type} · {s.reason})
                </span>
              </div>
              <button
                onClick={async () => {
                  await api.deleteSuppression(s.id);
                  await load();
                }}
                className="text-rose-600 hover:underline"
              >
                Remove
              </button>
            </div>
          ))}
          {suppressions.length === 0 && <p className="text-xs text-slate-500">Suppression list is empty.</p>}
        </div>
      </Card>
    </div>
    </div>
  );
}
