import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Database,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { Section } from "@astryxdesign/core/Section";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, StackItem, VStack } from "@astryxdesign/core/Stack";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  CatalogMatchItem,
  CatalogRouteItem,
  CatalogSummaryResponse,
} from "../api/client";
import { formatTime, LoadingState, StatusIndicator } from "../components/ui";

const PAGE_SIZE = 50;

const ROUTE_TYPE_LABELS: Record<string, string> = {
  converter_pair: "Converter Pair",
  standalone_tool: "Standalone Tool",
  category: "Category Hub",
  discipline: "Discipline Hub",
  main: "Core Page",
  tool: "Tool",
};

export function CatalogView({
  onNotify,
  onNavigate,
  onOpenSeoAudit,
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  onOpenSeoAudit: (url: string) => void;
  embedded?: boolean;
}) {
  const [summary, setSummary] = useState<CatalogSummaryResponse | null>(null);
  const [loadingSummary, setLoadingSummary] = useState(true);

  // Route table filters & server pagination
  const [searchInput, setSearchInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [indexScope, setIndexScope] = useState<"all" | "indexable" | "noindex">("all");
  const [routeType, setRouteType] = useState("");
  const [category, setCategory] = useState("");
  const [offset, setOffset] = useState(0);

  const [routes, setRoutes] = useState<CatalogRouteItem[]>([]);
  const [totalRoutes, setTotalRoutes] = useState(0);
  const [loadingRoutes, setLoadingRoutes] = useState(true);

  // Live site scrape sync
  const [includeCurrency, setIncludeCurrency] = useState(true);
  const [syncing, setSyncing] = useState(false);

  // Interactive BM25 matcher tester
  const [matchAnchor, setMatchAnchor] = useState("kilogram to pound converter");
  const [matchSection, setMatchSection] = useState("Physics Resources");
  const [matchBrokenUrl, setMatchBrokenUrl] = useState("");
  const [matching, setMatching] = useState(false);
  const [matchResults, setMatchResults] = useState<CatalogMatchItem[] | null>(null);
  const [matchElapsedMs, setMatchElapsedMs] = useState<number | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(searchInput.trim());
      setOffset(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const loadSummary = useCallback(async () => {
    setLoadingSummary(true);
    try {
      const res = await api.getCatalogSummary();
      setSummary(res);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load catalog summary", "error");
    } finally {
      setLoadingSummary(false);
    }
  }, [onNotify]);

  const loadRoutes = useCallback(async () => {
    setLoadingRoutes(true);
    try {
      const res = await api.listCatalogRoutes({
        q: debouncedQuery || undefined,
        route_type: routeType || undefined,
        category: category || undefined,
        is_indexable:
          indexScope === "all" ? undefined : indexScope === "indexable",
        limit: PAGE_SIZE,
        offset,
      });
      setRoutes(res.items);
      setTotalRoutes(res.total);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load catalog routes", "error");
    } finally {
      setLoadingRoutes(false);
    }
  }, [debouncedQuery, routeType, category, indexScope, offset, onNotify]);

  useEffect(() => {
    void loadSummary();
  }, [loadSummary]);

  useEffect(() => {
    void loadRoutes();
  }, [loadRoutes]);

  const handleSyncCatalog = async () => {
    setSyncing(true);
    try {
      const res = await api.syncLiveCatalog(includeCurrency);
      setSummary(res.summary);
      setOffset(0);
      await loadRoutes();
      onNotify(
        `Synced ${res.summary.stats.total_routes.toLocaleString()} live routes (${res.summary.stats.indexable_routes.toLocaleString()} indexable) in ${res.elapsed_seconds}s`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Live catalog sync failed", "error");
    } finally {
      setSyncing(false);
    }
  };

  const handleTestMatch = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!matchAnchor.trim() && !matchSection.trim() && !matchBrokenUrl.trim()) {
      onNotify("Enter anchor text, section, or a broken URL to test BM25 matching", "error");
      return;
    }
    setMatching(true);
    try {
      const res = await api.testCatalogMatch({
        anchor_text: matchAnchor.trim() || null,
        page_section: matchSection.trim() || null,
        broken_url: matchBrokenUrl.trim() || null,
        limit: 5,
      });
      setMatchResults(res.matches);
      setMatchElapsedMs(res.elapsed_ms);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "BM25 match test failed", "error");
    } finally {
      setMatching(false);
    }
  };

  const clearFilters = () => {
    setSearchInput("");
    setDebouncedQuery("");
    setIndexScope("all");
    setRouteType("");
    setCategory("");
    setOffset(0);
  };

  const routeTypeOptions = useMemo(
    () => [
      { value: "", label: "All Route Types" },
      ...(summary?.facets.route_types ?? []).map((rt) => ({
        value: rt.value,
        label: `${ROUTE_TYPE_LABELS[rt.value] ?? rt.value} (${rt.count.toLocaleString()})`,
      })),
    ],
    [summary]
  );

  const categoryOptions = useMemo(
    () =>
      (summary?.facets.categories ?? []).map((cat) => ({
        value: cat.value,
        label: `${cat.value} (${cat.count.toLocaleString()})`,
      })),
    [summary]
  );

  const stats = summary?.stats;
  const scrapeStats = summary?.scrape_stats ?? {};
  const sitemapEntries = Object.entries(scrapeStats.sitemaps ?? {});
  const isProdDb = stats?.source === "mariadb_prod";
  const hasFilters = Boolean(debouncedQuery || routeType || category || indexScope !== "all");
  const activePage = Math.floor(offset / PAGE_SIZE) + 1;
  const totalPages = Math.max(1, Math.ceil(totalRoutes / PAGE_SIZE));
  const startRow = totalRoutes === 0 ? 0 : offset + 1;
  const endRow = Math.min(offset + routes.length, totalRoutes);

  if (loadingSummary && !summary) {
    return <LoadingState text="Loading target site catalog..." />;
  }

  const catalogActions = (
    <HStack gap={2} align="center" wrap="wrap">
      <CheckboxInput
        label="Include currency pairs"
        size="sm"
        value={includeCurrency}
        isDisabled={isProdDb || syncing}
        onChange={(checked) => setIncludeCurrency(checked)}
      />
      <Button
        variant="primary"
        size="sm"
        isLoading={syncing}
        isDisabled={syncing || isProdDb}
        icon={<RefreshCw className="w-3.5 h-3.5" />}
        label={syncing ? "Syncing Live Site..." : "Sync Live Site"}
        onClick={() => void handleSyncCatalog()}
      />
    </HStack>
  );

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        embedded ? undefined : (
          <LayoutHeader hasDivider>
            <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
              <VStack gap={0.5}>
                <HStack gap={2} align="center" wrap="wrap">
                  <Heading level={1}>Target Site Catalog</Heading>
                  {summary?.site_base_url && (
                    <Badge variant="info" label={summary.site_base_url} />
                  )}
                </HStack>
                <Text type="supporting" color="secondary">
                  Live route inventory, sitemap SEO indexability boundary, and BM25 broken-link replacement matcher
                </Text>
              </VStack>
              {catalogActions}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={5}>
            {embedded && <HStack justify="end">{catalogActions}</HStack>}
            {/* Summary Bento Grid */}
            <Grid columns={{ minWidth: 210 }} gap={3}>
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Total Catalog Routes
                  </Text>
                  <Text type="display-2" weight="bold" hasTabularNumbers>
                    {(stats?.total_routes ?? 0).toLocaleString()}
                  </Text>
                  <Text type="supporting" color="secondary" hasTabularNumbers>
                    {(scrapeStats.physical_converter_pairs ?? 0).toLocaleString()} physical ·{" "}
                    {(scrapeStats.currency_pairs ?? 0).toLocaleString()} currency
                  </Text>
                </VStack>
              </Card>

              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Indexable SEO Boundary
                  </Text>
                  <HStack gap={2} align="center">
                    <Text type="display-2" weight="bold" color="primary" hasTabularNumbers>
                      {(stats?.indexable_routes ?? 0).toLocaleString()}
                    </Text>
                    <Badge variant="info" label={`${stats?.indexable_pct ?? 0}%`} />
                  </HStack>
                  <Text type="supporting" color="secondary">
                    XML sitemap URLs (index, follow)
                  </Text>
                </VStack>
              </Card>

              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Categories &amp; Standalone
                  </Text>
                  <Text type="display-2" weight="bold" hasTabularNumbers>
                    {(scrapeStats.categories ?? categoryOptions.length).toLocaleString()}
                  </Text>
                  <Text type="supporting" color="secondary" hasTabularNumbers>
                    {(scrapeStats.standalone_tools ?? 0).toLocaleString()} standalone tools ·{" "}
                    {(scrapeStats.disciplines ?? 0).toLocaleString()} disciplines
                  </Text>
                </VStack>
              </Card>

              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Catalog Adapter Health
                  </Text>
                  <StatusIndicator
                    variant={
                      summary?.ping.status === "json_catalog" || summary?.ping.status === "ok"
                        ? "success"
                        : summary?.ping.status === "static_fallback"
                          ? "warning"
                          : "error"
                    }
                    text={stats?.source ?? summary?.ping.status ?? "unknown"}
                  />
                  <Text type="supporting" color="secondary">
                    Synced: {formatTime(stats?.scraped_at)}
                  </Text>
                </VStack>
              </Card>
            </Grid>

            {stats?.source === "static_catalog" && (
              <Banner
                status="warning"
                title="Using built-in 15-item fallback catalog"
                description="Click Sync Live Site above to scrape all live routes and indexable sitemaps from your target domain."
                endContent={
                  <Button
                    variant="secondary"
                    size="sm"
                    label="Sync Live Site Now"
                    isLoading={syncing}
                    onClick={() => void handleSyncCatalog()}
                  />
                }
              />
            )}

            {/* Sitemap Breakdown */}
            {sitemapEntries.length > 0 && (
              <Card padding={4} elevation="low">
                <HStack justify="between" align="center" gap={3} wrap="wrap">
                  <HStack gap={2} align="center">
                    <ShieldCheck className="w-4 h-4" />
                    <Text type="label">Live Sitemap Index Coverage</Text>
                  </HStack>
                  <HStack gap={2} align="center" wrap="wrap">
                    {sitemapEntries.map(([name, count]) => (
                      <Badge
                        key={name}
                        variant="neutral"
                        label={`${name}: ${count.toLocaleString()}`}
                      />
                    ))}
                  </HStack>
                </HStack>
              </Card>
            )}

            {/* Interactive BM25 Outreach Matcher */}
            <Card padding={5} elevation="low">
              <VStack gap={3}>
                <HStack justify="between" align="center" wrap="wrap" gap={2}>
                  <VStack gap={0.5}>
                    <Heading level={3}>Live BM25 Broken-Link Match Tester</Heading>
                    <Text type="supporting" color="secondary">
                      Preview how Discovery ranks canonical vs. noindex pages for an outreach anchor text or broken URL (cutoff &ge; 0.10)
                    </Text>
                  </VStack>
                  {matchElapsedMs !== null && (
                    <Badge variant="info" label={`Matched in ${matchElapsedMs} ms`} />
                  )}
                </HStack>

                <Divider />

                <form onSubmit={(e) => void handleTestMatch(e)}>
                  <HStack gap={2} align="end" wrap="wrap">
                    <StackItem size="fill">
                      <TextInput
                        label="Anchor Text"
                        size="sm"
                        placeholder="e.g. kilogram to pound"
                        value={matchAnchor}
                        onChange={(val) => setMatchAnchor(val)}
                        hasClear
                      />
                    </StackItem>
                    <StackItem size="fill">
                      <TextInput
                        label="Page Section"
                        size="sm"
                        placeholder="e.g. Physics Resources"
                        value={matchSection}
                        onChange={(val) => setMatchSection(val)}
                        hasClear
                      />
                    </StackItem>
                    <StackItem size="fill">
                      <TextInput
                        label="Broken URL (optional)"
                        size="sm"
                        placeholder="https://old.edu/calc.htm"
                        value={matchBrokenUrl}
                        onChange={(val) => setMatchBrokenUrl(val)}
                        hasClear
                      />
                    </StackItem>
                    <Button
                      type="submit"
                      variant="primary"
                      size="sm"
                      isLoading={matching}
                      isDisabled={matching}
                      icon={<Sparkles className="w-3.5 h-3.5" />}
                      label="Test Match"
                    />
                  </HStack>
                </form>

                {matchResults !== null && (
                  <Section variant="muted" padding={3}>
                    {matchResults.length === 0 ? (
                      <EmptyState
                        title="No catalog matches"
                        description="No indexed routes matched those query tokens."
                        isCompact
                      />
                    ) : (
                      <VStack gap={2}>
                        {matchResults.map((m) => (
                          <HStack
                            key={m.url}
                            justify="between"
                            align="center"
                            gap={3}
                            wrap="wrap"
                          >
                            <HStack gap={2} align="center" wrap="wrap">
                              <Badge
                                variant={m.passes_threshold ? "success" : "neutral"}
                                label={`Score ${m.score.toFixed(4)}`}
                              />
                              <Text type="label">{m.title}</Text>
                              <Link href={m.url} isExternalLink>
                                <Text type="code" color="secondary">
                                  /{m.slug}
                                </Text>
                              </Link>
                            </HStack>
                            <Button
                              variant="secondary"
                              size="sm"
                              label="Run SEO Audit"
                              onClick={() => {
                                onOpenSeoAudit(m.url);
                                onNavigate("seo_studio");
                              }}
                            />
                          </HStack>
                        ))}
                      </VStack>
                    )}
                  </Section>
                )}
              </VStack>
            </Card>

            {/* Server-Paginated Route Explorer */}
            <Card padding={5} elevation="low">
              <VStack gap={4}>
                <HStack justify="between" align="center" wrap="wrap" gap={2}>
                  <VStack gap={0.5}>
                    <HStack gap={2} align="center">
                      <Database className="w-4 h-4" />
                      <Heading level={3}>Catalog Route Explorer</Heading>
                    </HStack>
                    <Text type="supporting" color="secondary" hasTabularNumbers>
                      Showing {startRow.toLocaleString()}–{endRow.toLocaleString()} of{" "}
                      {totalRoutes.toLocaleString()} matching route(s)
                    </Text>
                  </VStack>

                  <SegmentedControl
                    value={indexScope}
                    onChange={(val) => {
                      setIndexScope(val as "all" | "indexable" | "noindex");
                      setOffset(0);
                    }}
                    label="SEO indexability scope"
                    size="sm"
                  >
                    <SegmentedControlItem
                      value="all"
                      label={`All (${(stats?.total_routes ?? 0).toLocaleString()})`}
                    />
                    <SegmentedControlItem
                      value="indexable"
                      label={`Indexable (${(stats?.indexable_routes ?? 0).toLocaleString()})`}
                    />
                    <SegmentedControlItem value="noindex" label="Noindex Only" />
                  </SegmentedControl>
                </HStack>

                <HStack gap={2} align="center" wrap="wrap">
                  <StackItem size="fill">
                    <TextInput
                      type="search"
                      size="sm"
                      label="Search catalog routes"
                      isLabelHidden
                      placeholder="Search slug, title, category, or unit tags (e.g. kg-to-lbs, torque, eur)..."
                      value={searchInput}
                      onChange={(val) => setSearchInput(val)}
                      startIcon={<Search className="w-3.5 h-3.5" />}
                      hasClear
                    />
                  </StackItem>
                  <Selector
                    label="Filter by route type"
                    isLabelHidden
                    size="sm"
                    width={210}
                    options={routeTypeOptions}
                    value={routeType}
                    onChange={(val) => {
                      setRouteType(val ?? "");
                      setOffset(0);
                    }}
                  />
                  <Selector
                    label="Filter by category"
                    isLabelHidden
                    size="sm"
                    width={220}
                    hasSearch
                    hasClear
                    placeholder="All Categories"
                    options={categoryOptions}
                    value={category || null}
                    onChange={(val) => {
                      setCategory(val ?? "");
                      setOffset(0);
                    }}
                  />
                  {hasFilters && (
                    <Button
                      variant="ghost"
                      size="sm"
                      label="Clear filters"
                      onClick={clearFilters}
                    />
                  )}
                </HStack>

                {hasFilters && (
                  <Banner
                    status="info"
                    title="Filtered catalog slice"
                    description={`Showing ${totalRoutes.toLocaleString()} matching route(s) out of ${(stats?.total_routes ?? 0).toLocaleString()} total routes.`}
                    endContent={
                      <Button
                        variant="secondary"
                        size="sm"
                        label="Reset All Filters"
                        onClick={clearFilters}
                      />
                    }
                  />
                )}

                {loadingRoutes && routes.length === 0 ? (
                  <LoadingState text="Querying catalog routes..." />
                ) : (
                  <StackItem isScrollable>
                    <Table density="compact" dividers="rows" hasHover>
                      <TableHeader>
                        <TableRow isHeaderRow>
                          <TableHeaderCell>Route / Tags</TableHeaderCell>
                          <TableHeaderCell>Title</TableHeaderCell>
                          <TableHeaderCell>Type &amp; Category</TableHeaderCell>
                          <TableHeaderCell>SEO Boundary</TableHeaderCell>
                          <TableHeaderCell>Actions</TableHeaderCell>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {routes.length === 0 ? (
                          <TableRow>
                            <TableCell colSpan={5}>
                              <EmptyState
                                title="No matching routes"
                                description="No catalog routes match your current search or filters."
                                isCompact
                                actions={
                                  hasFilters ? (
                                    <Button
                                      variant="secondary"
                                      size="sm"
                                      label="Clear Filters"
                                      onClick={clearFilters}
                                    />
                                  ) : undefined
                                }
                              />
                            </TableCell>
                          </TableRow>
                        ) : (
                          routes.map((row) => (
                            <TableRow key={row.url}>
                              <TableCell>
                                <VStack gap={1}>
                                  <Link href={row.url} isExternalLink>
                                    <Text type="code" maxLines={1}>
                                      /{row.slug}
                                    </Text>
                                  </Link>
                                  {row.tags.length > 0 && (
                                    <HStack gap={1} align="center" wrap="wrap">
                                      {row.tags.slice(0, 3).map((tag) => (
                                        <Badge key={tag} variant="neutral" label={tag} />
                                      ))}
                                    </HStack>
                                  )}
                                </VStack>
                              </TableCell>
                              <TableCell>
                                <Text type="label" maxLines={1}>
                                  {row.title}
                                </Text>
                              </TableCell>
                              <TableCell>
                                <HStack gap={1.5} align="center" wrap="wrap">
                                  <Badge
                                    variant="info"
                                    label={ROUTE_TYPE_LABELS[row.route_type] ?? row.route_type}
                                  />
                                  {row.category && (
                                    <Text type="supporting" color="secondary">
                                      {row.category}
                                    </Text>
                                  )}
                                </HStack>
                              </TableCell>
                              <TableCell>
                                <Badge
                                  variant={row.is_indexable ? "success" : "neutral"}
                                  label={row.is_indexable ? "index, follow" : "noindex, follow"}
                                />
                              </TableCell>
                              <TableCell>
                                <HStack gap={1.5} justify="end" align="center" wrap="nowrap">
                                  <Button
                                    variant="ghost"
                                    size="sm"
                                    label="Match"
                                    onClick={() => {
                                      setMatchAnchor(row.title);
                                      setMatchSection(row.category || "");
                                      setMatchBrokenUrl("");
                                    }}
                                  />
                                  <Button
                                    variant="secondary"
                                    size="sm"
                                    label="SEO Audit"
                                    onClick={() => {
                                      onOpenSeoAudit(row.url);
                                      onNavigate("seo_studio");
                                    }}
                                  />
                                </HStack>
                              </TableCell>
                            </TableRow>
                          ))
                        )}
                      </TableBody>
                    </Table>
                  </StackItem>
                )}

                {totalRoutes > PAGE_SIZE && (
                  <HStack justify="between" align="center" wrap="wrap" gap={2}>
                    <Text type="supporting" color="secondary" hasTabularNumbers>
                      Page {activePage.toLocaleString()} of {totalPages.toLocaleString()} (
                      {totalRoutes.toLocaleString()} routes)
                    </Text>
                    <HStack gap={1.5} align="center">
                      <Button
                        variant="secondary"
                        size="sm"
                        label="Previous page"
                        isDisabled={offset === 0 || loadingRoutes}
                        icon={<ChevronLeft className="w-3.5 h-3.5" />}
                        onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                      >
                        Prev
                      </Button>
                      <Button
                        variant="secondary"
                        size="sm"
                        label="Next page"
                        isDisabled={offset + PAGE_SIZE >= totalRoutes || loadingRoutes}
                        endContent={<ChevronRight className="w-3.5 h-3.5" />}
                        onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                      >
                        Next
                      </Button>
                    </HStack>
                  </HStack>
                )}
              </VStack>
            </Card>
          </VStack>
        </LayoutContent>
      }
    />
  );
}
