import React, { useEffect, useState } from "react";
import { Play, RefreshCw, Search, ShieldBan, Trash2 } from "lucide-react";
import { AlertDialog } from "@astryxdesign/core/AlertDialog";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { List, ListItem } from "@astryxdesign/core/List";
import { Grid } from "@astryxdesign/core/Grid";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, StackItem, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  QueryItem,
  SearchStatusResponse,
  SuppressionItem,
  TestSearchResultItem,
} from "../api/client";
import { formatTime } from "../components/ui";

const QUERY_CATEGORY_OPTIONS = [
  { value: "broken_link", label: "Broken Link (Anchor)" },
  { value: "libguide", label: "LibGuide (Broken Link)" },
  { value: "brand_mention", label: "Unlinked Brand Mention" },
  { value: "competitor_resource", label: "Competitor Resource" },
  { value: "topic_match", label: "Topic Context Match" },
];

const QUERY_CATEGORY_FILTER_OPTIONS = [
  { value: "all", label: "All Modes" },
  ...QUERY_CATEGORY_OPTIONS,
];

const QUERY_HINTS: Record<string, string> = {
  broken_link: 'e.g. intitle:"resources" "unit conversion" site:.edu',
  libguide: 'e.g. "libguides" "unit converter" site:.edu',
  brand_mention: 'e.g. "Toolbox24" -site:toolbox24.org',
  competitor_resource: "e.g. unitconverters.net or torque converter",
  topic_match: 'e.g. intitle:"physics formulas" "calculators" site:.edu',
};

export function QueriesSuppressionView({
  onNotify,
  mode = "all",
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  mode?: "all" | "discovery" | "suppression";
  embedded?: boolean;
}) {
  const [queries, setQueries] = useState<QueryItem[]>([]);
  const [suppressions, setSuppressions] = useState<SuppressionItem[]>([]);
  const [queryText, setQueryText] = useState("");
  const [queryCategory, setQueryCategory] = useState("broken_link");
  const [categoryFilter, setCategoryFilter] = useState("all");
  const [runningMode, setRunningMode] = useState(false);
  const [supValue, setSupValue] = useState("");
  const [checkResult, setCheckResult] = useState<string | null>(null);
  const [searchStatus, setSearchStatus] = useState<SearchStatusResponse | null>(null);
  const [testQuery, setTestQuery] = useState("");
  const [testProvider, setTestProvider] = useState("");
  const [testResults, setTestResults] = useState<TestSearchResultItem[] | null>(null);
  const [usedProvider, setUsedProvider] = useState<string | null>(null);
  const [testCached, setTestCached] = useState<boolean>(false);
  const [bypassCache, setBypassCache] = useState<boolean>(false);
  const [searching, setSearching] = useState(false);

  const [pendingDelete, setPendingDelete] = useState<
    { kind: "query" | "suppression"; id: number; label: string } | null
  >(null);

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
        bypass_cache: bypassCache,
      });
      setTestResults(res.results);
      setUsedProvider(res.provider_used);
      setTestCached(Boolean(res.cached));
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
      await api.createQuery({ query_text: queryText.trim(), category: queryCategory });
      setQueryText("");
      onNotify(`Query added (${queryCategory})`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to add query", "error");
    }
  };

  const handleRunModeNow = async () => {
    setRunningMode(true);
    try {
      const res = await api.runDiscoveryMode({
        mode: queryCategory === "libguide" ? "broken_link" : queryCategory,
        target: queryText.trim() || null,
        limit: 10,
        persist: true,
      });
      const createdCount = Number(res.prospects_created ?? 0);
      onNotify(`Discovery (${queryCategory}) completed: ${createdCount} new prospect(s)`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Discovery mode run failed", "error");
    } finally {
      setRunningMode(false);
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
          ? `Blocked (${res.matches.join(", ")})`
          : `Clear (checked: ${res.chain.join(" / ")})`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Check failed", "error");
    }
  };

  const confirmRemove = async () => {
    if (!pendingDelete) return;
    try {
      if (pendingDelete.kind === "query") {
        await api.deleteQuery(pendingDelete.id);
        onNotify("Query deleted");
      } else {
        await api.deleteSuppression(pendingDelete.id);
        onNotify("Removed from suppression list");
      }
      setPendingDelete(null);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Removal failed", "error");
    }
  };

  const providerOptions = [
    { value: "", label: "Auto Router" },
    ...(searchStatus?.providers ?? []).map((p) => ({ value: p, label: p })),
  ];

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        embedded ? undefined : (
          <LayoutHeader hasDivider>
            <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
              <VStack gap={0.5}>
                <Heading level={1}>Queries &amp; Suppression Control</Heading>
                <Text type="supporting" color="secondary">
                  Google CSE 100/day PT quota, live discovery tester, SSRF-safe query queue, and global blocklist
                </Text>
              </VStack>
              <Button
                variant="ghost"
                size="sm"
                isIconOnly
                label="Refresh queries and suppression"
                icon={<RefreshCw className="w-3.5 h-3.5" />}
                onClick={() => void load()}
              />
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={5}>
            {/* Search Providers & Google CSE Quota */}
            {(mode === "all" || mode === "discovery") && (
            <Card padding={5} elevation="low">
              <VStack gap={4}>
                <HStack justify="between" align="center" gap={3} wrap="wrap">
                  <VStack gap={0.5}>
                    <Heading level={3}>
                      Search Providers &amp; Google Custom Search Quota (100/day PT)
                    </Heading>
                    <Text type="supporting" color="secondary">
                      {searchStatus
                        ? `Active providers: ${searchStatus.providers.join(" -> ")} · Resets midnight America/Los_Angeles`
                        : "Loading search quota..."}
                    </Text>
                  </VStack>
                  {searchStatus && (
                    <StackItem className="min-w-64">
                      <ProgressBar
                        label={`Google CSE (${searchStatus.google_cse.date_pt} PT)`}
                        value={searchStatus.google_cse.used}
                        max={Math.max(1, searchStatus.google_cse.daily_limit)}
                        hasValueLabel
                        formatValueLabel={(v, m) => `${v}/${m} used`}
                        variant={
                          searchStatus.google_cse.enabled
                            ? searchStatus.google_cse.remaining > 0
                              ? "success"
                              : "warning"
                            : "neutral"
                        }
                      />
                    </StackItem>
                  )}
                </HStack>

                <Divider />

                <form onSubmit={(e) => void handleTestSearch(e)}>
                  <HStack gap={2} align="center" wrap="wrap">
                    <StackItem size="fill" className="min-w-64">
                      <TextInput
                        label="Live search test query"
                        isLabelHidden
                        placeholder='Run live search test (e.g. "unit converter" site:.edu)'
                        value={testQuery}
                        onChange={(val) => setTestQuery(val)}
                      />
                    </StackItem>
                    <Selector
                      label="Search provider"
                      isLabelHidden
                      width={160}
                      options={providerOptions}
                      value={testProvider}
                      onChange={(val) => setTestProvider(val)}
                    />
                    <CheckboxInput
                      label="Bypass 24h cache (live)"
                      value={bypassCache}
                      onChange={(checked) => setBypassCache(checked)}
                    />
                    <Button
                      type="submit"
                      variant="primary"
                      isLoading={searching}
                      isDisabled={searching}
                      icon={<Search className="w-3.5 h-3.5" />}
                      label={searching ? "Searching..." : "Test Search"}
                    />
                  </HStack>
                </form>

                {testResults && (
                  <VStack gap={3}>
                    <HStack gap={2} align="center">
                      <Text type="supporting" color="secondary">
                        Provider used: <Text type="code">{usedProvider ?? "none"}</Text> ·{" "}
                        {testResults.length} results
                      </Text>
                      <Badge
                        variant={testCached ? "success" : "info"}
                        label={testCached ? "Cached (0 quota)" : "Live API"}
                      />
                    </HStack>
                    <ScrollableArea axis="block" height={280} label="Search test results">
                      <List hasDividers density="compact" edge="flush">
                        {testResults.map((r) => (
                          <ListItem
                            key={r.url}
                            align="first-line"
                            label={
                              <Link href={r.url} isExternalLink>
                                {r.rank}. {r.title || r.url}
                              </Link>
                            }
                            description={
                              <VStack gap={0.5}>
                                <Text type="code" color="secondary" maxLines={1}>
                                  {r.url}
                                </Text>
                                {r.snippet && (
                                  <Text type="supporting" color="secondary" textWrap="pretty">
                                    {r.snippet}
                                  </Text>
                                )}
                              </VStack>
                            }
                          />
                        ))}
                      </List>
                    </ScrollableArea>
                  </VStack>
                )}
              </VStack>
            </Card>
            )}

            {/* Discovery Query Queue + Suppression List */}
            <Grid columns={mode === "all" ? { minWidth: 340, max: 2 } : 1} gap={5}>
              {(mode === "all" || mode === "discovery") && (
              <Card padding={5} elevation="low">
                <VStack gap={4}>
                  <HStack justify="between" align="center" gap={2} wrap="wrap">
                    <VStack gap={0.5}>
                      <Heading level={3}>Discovery Query Queue</Heading>
                      <Text type="supporting" color="secondary">
                        SSRF-safe search queries across broken links, brand mentions, competitors, and topics
                      </Text>
                    </VStack>
                    <Selector
                      label="Filter query mode"
                      isLabelHidden
                      size="sm"
                      width={185}
                      options={QUERY_CATEGORY_FILTER_OPTIONS}
                      value={categoryFilter}
                      onChange={(val) => setCategoryFilter(val)}
                    />
                  </HStack>

                  <form onSubmit={(e) => void addQuery(e)}>
                    <VStack gap={2}>
                      <HStack gap={2} align="center" wrap="wrap">
                        <Selector
                          label="Discovery mode"
                          isLabelHidden
                          size="sm"
                          width={200}
                          options={QUERY_CATEGORY_OPTIONS}
                          value={queryCategory}
                          onChange={(val) => setQueryCategory(val)}
                        />
                        <StackItem size="fill" className="min-w-48">
                          <TextInput
                            label="Discovery query"
                            isLabelHidden
                            placeholder={QUERY_HINTS[queryCategory] ?? QUERY_HINTS.broken_link}
                            value={queryText}
                            onChange={(val) => setQueryText(val)}
                          />
                        </StackItem>
                        <Button type="submit" variant="primary" label="Add Query" />
                        <Button
                          variant="secondary"
                          isLoading={runningMode}
                          isDisabled={
                            runningMode ||
                            (queryCategory !== "brand_mention" && !queryText.trim())
                          }
                          label={runningMode ? "Running..." : "Run Mode Now"}
                          onClick={() => void handleRunModeNow()}
                        />
                      </HStack>
                    </VStack>
                  </form>

                  <Divider />

                  <List hasDividers density="compact" edge="flush">
                    {queries
                      .filter((q) => categoryFilter === "all" || q.category === categoryFilter)
                      .map((q) => (
                      <ListItem
                        key={q.id}
                        align="first-line"
                        label={q.query_text}
                        description={`Runs: ${q.total_runs} · Found: ${q.prospects_found} · Last: ${formatTime(q.last_run_at)}`}
                        endContent={
                          <HStack gap={1.5} align="center">
                            <Badge variant="info" label={q.category} />
                            <Button
                              variant="secondary"
                              size="sm"
                              isIconOnly
                              icon={<Play className="w-3.5 h-3.5" />}
                              label="Run Search Now"
                              tooltip="Run Search Now"
                              onClick={() => void runQuery(q.id)}
                            />
                            <Button
                              variant="destructive"
                              size="sm"
                              isIconOnly
                              icon={<Trash2 className="w-3.5 h-3.5" />}
                              label="Delete Query"
                              tooltip="Delete Query"
                              onClick={() =>
                                setPendingDelete({
                                  kind: "query",
                                  id: q.id,
                                  label: q.query_text,
                                })
                              }
                            />
                          </HStack>
                        }
                      />
                    ))}
                  </List>
                  {queries.length === 0 && (
                    <EmptyState title="No saved search queries yet" isCompact />
                  )}
                </VStack>
              </Card>
              )}

              {(mode === "all" || mode === "suppression") && (
              <Card padding={5} elevation="low">
                <VStack gap={4}>
                  <VStack gap={0.5}>
                    <Heading level={3}>Do-Not-Contact / Blocked List</Heading>
                    <Text type="supporting" color="secondary">
                      Emails and domains skipped automatically across outreach and submissions
                    </Text>
                  </VStack>

                  <form onSubmit={(e) => void addSup(e)}>
                    <HStack gap={2} align="center" wrap="wrap">
                      <StackItem size="fill" className="min-w-44">
                        <TextInput
                          label="Email or domain to block"
                          isLabelHidden
                          placeholder="email@domain.com or domain.com"
                          value={supValue}
                          onChange={(val) => setSupValue(val)}
                        />
                      </StackItem>
                      <Button
                        variant="secondary"
                        label="Check"
                        onClick={() => void checkSup()}
                      />
                      <Button
                        type="submit"
                        variant="destructive"
                        icon={<ShieldBan className="w-3.5 h-3.5" />}
                        label="Add Block"
                      />
                    </HStack>
                  </form>

                  {checkResult && (
                    <Banner
                      status={checkResult.startsWith("Blocked") ? "warning" : "info"}
                      container="card"
                      title={checkResult}
                    />
                  )}

                  <Divider />

                  <ScrollableArea axis="block" height={380} label="Blocked list">
                    {suppressions.length === 0 ? (
                      <EmptyState title="Blocked list is empty" isCompact />
                    ) : (
                      <List hasDividers density="compact" edge="flush">
                        {suppressions.map((s) => (
                          <ListItem
                            key={s.id}
                            label={s.value}
                            description={`${s.entry_type} · ${s.reason}`}
                            endContent={
                              <Button
                                variant="ghost"
                                size="sm"
                                label="Remove"
                                onClick={() =>
                                  setPendingDelete({
                                    kind: "suppression",
                                    id: s.id,
                                    label: s.value,
                                  })
                                }
                              />
                            }
                          />
                        ))}
                      </List>
                    )}
                  </ScrollableArea>
                </VStack>
              </Card>
              )}
            </Grid>
          </VStack>

          <AlertDialog
            isOpen={pendingDelete !== null}
            onOpenChange={(open) => {
              if (!open) setPendingDelete(null);
            }}
            title={
              pendingDelete?.kind === "query"
                ? "Delete Discovery Query?"
                : "Remove Suppression Entry?"
            }
            description={
              pendingDelete
                ? `Remove "${pendingDelete.label}" permanently?`
                : "Confirm removal."
            }
            actionLabel="Remove"
            cancelLabel="Cancel"
            actionVariant="destructive"
            onAction={() => void confirmRemove()}
          />
        </LayoutContent>
      }
    />
  );
}
