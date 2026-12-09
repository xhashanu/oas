import { useEffect, useState } from "react";
import { ColumnDef } from "@tanstack/react-table";
import {
  AlertTriangle,
  Bot,
  Gauge,
  GitPullRequest,
  Globe,
  Play,
  RefreshCw,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { CodeBlock } from "@astryxdesign/core/CodeBlock";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { Section } from "@astryxdesign/core/Section";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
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
  SeoAuditItem,
  SeoAuditSummary,
  SeoProposePrResponse,
} from "../api/client";
import { DataTable } from "../components/DataTable";
import { Sheet } from "../components/Sheet";
import { formatTime, LoadingState, StatusBadge, StatusIndicator } from "../components/ui";

function ScoreBar({ score, label }: { score: number; label: string }) {
  const variant = score >= 80 ? "success" : score >= 60 ? "warning" : "error";
  return (
    <div style={{ minWidth: 105 }}>
      <ProgressBar
        label={label}
        isLabelHidden
        value={score}
        max={100}
        hasValueLabel
        variant={variant}
      />
    </div>
  );
}

export function SeoAuditStudioView({
  onNotify,
  initialAuditUrl,
  onClearInitialUrl,
  mode = "all",
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  initialAuditUrl?: string | null;
  onClearInitialUrl?: () => void;
  mode?: "all" | "audit" | "parity";
  embedded?: boolean;
}) {
  const [audits, setAudits] = useState<SeoAuditItem[]>([]);
  const [summary, setSummary] = useState<SeoAuditSummary>({
    total_audits: 0,
    avg_overall_score: 0,
    avg_geo_score: 0,
    total_critical: 0,
    total_high: 0,
  });
  const [loading, setLoading] = useState(true);
  const [onlyCritical, setOnlyCritical] = useState(false);
  const [auditTypeFilter, setAuditTypeFilter] = useState<"all" | "page" | "sitemap_parity">(
    mode === "parity" ? "sitemap_parity" : mode === "audit" ? "page" : "all"
  );

  // Run controls
  const [urlInput, setUrlInput] = useState("");
  const [forceRun, setForceRun] = useState(false);
  const [checkLinks, setCheckLinks] = useState(false);
  const [checkSpa, setCheckSpa] = useState(false);
  const [fetchCwv, setFetchCwv] = useState(true);
  const [running, setRunning] = useState(false);
  const [runningParity, setRunningParity] = useState(false);

  // Slide-over detail
  const [selectedAudit, setSelectedAudit] = useState<SeoAuditItem | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  // PR preview & creation modal
  const [prModalOpen, setPrModalOpen] = useState(false);
  const [prPreview, setPrPreview] = useState<SeoProposePrResponse | null>(null);
  const [prPreviewTab, setPrPreviewTab] = useState<string>("diff");
  const [prBusy, setPrBusy] = useState(false);

  const loadAudits = async () => {
    setLoading(true);
    try {
      const res = await api.listSeoAudits({
        audit_type: auditTypeFilter,
        has_critical: onlyCritical ? true : undefined,
        limit: 100,
      });
      setAudits(res.items);
      setSummary(res.summary);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load SEO audits", "error");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    setAuditTypeFilter(mode === "parity" ? "sitemap_parity" : mode === "audit" ? "page" : "all");
  }, [mode]);

  useEffect(() => {
    void loadAudits();
  }, [onlyCritical, auditTypeFilter]);

  useEffect(() => {
    if (initialAuditUrl) {
      setUrlInput(initialAuditUrl);
      onClearInitialUrl?.();
    }
  }, [initialAuditUrl]);

  const openDetail = async (id: number) => {
    setLoadingDetail(true);
    try {
      const detail = await api.getSeoAuditDetail(id);
      setSelectedAudit(detail);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load audit detail", "error");
    } finally {
      setLoadingDetail(false);
    }
  };

  const handleRunSingle = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!urlInput.trim()) return;
    setRunning(true);
    try {
      const res = await api.runSeoAudit({
        url: urlInput.trim(),
        force: forceRun,
        check_internal_links: checkLinks,
        check_spa: checkSpa,
        fetch_cwv: fetchCwv,
      });
      if (res.audit) {
        onNotify(
          res.audit.cached
            ? `Returned cached audit for ${res.audit.page_url} (within 24h cooldown)`
            : `Audited ${res.audit.page_url} — Overall ${res.audit.overall_score} | GEO ${res.audit.geo_score}`
        );
        setSelectedAudit(res.audit);
      }
      await loadAudits();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Audit failed", "error");
    } finally {
      setRunning(false);
    }
  };

  const handleRunSitemapParity = async () => {
    setRunningParity(true);
    try {
      const res = await api.runSitemapParityAudit({ force: forceRun });
      if (res.audit) {
        onNotify(
          res.audit.cached
            ? `Returned cached sitemap parity audit (${res.audit.page_url})`
            : `Sitemap parity complete: Tech score ${res.audit.technical_score}`
        );
        setSelectedAudit(res.audit);
      }
      await loadAudits();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Sitemap parity audit failed", "error");
    } finally {
      setRunningParity(false);
    }
  };

  const handleRunBatch = async () => {
    setRunning(true);
    try {
      const res = await api.runSeoAudit({
        limit: 5,
        force: forceRun,
        check_internal_links: checkLinks,
        check_spa: checkSpa,
      });
      onNotify(
        `Batch complete: ${res.audited_count ?? 0} page(s) processed (${res.cached_count ?? 0} cached)`
      );
      await loadAudits();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Batch audit failed", "error");
    } finally {
      setRunning(false);
    }
  };

  const handlePreviewPr = async () => {
    if (!selectedAudit) return;
    setPrBusy(true);
    setPrModalOpen(true);
    setPrPreview(null);
    setPrPreviewTab("diff");
    try {
      const preview = await api.proposeSeoFixPr(selectedAudit.id, { dry_run: true });
      setPrPreview(preview);
      if (!preview.patch_result?.diff && preview.operations.some((o) => o.relative_path?.endsWith(".sql"))) {
        setPrPreviewTab("sql");
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to preview fix PR", "error");
      setPrModalOpen(false);
    } finally {
      setPrBusy(false);
    }
  };

  const handleCreateLivePr = async () => {
    if (!selectedAudit) return;
    setPrBusy(true);
    try {
      const live = await api.proposeSeoFixPr(selectedAudit.id, { dry_run: false });
      setPrPreview(live);
      if (live.patch_result?.pr_url) {
        onNotify(`Created Fix PR: ${live.patch_result.pr_url}`);
      } else {
        onNotify(live.message || "Remediation proposal saved");
      }
      await loadAudits();
      await openDetail(selectedAudit.id);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "PR creation failed", "error");
    } finally {
      setPrBusy(false);
    }
  };

  const columns: ColumnDef<SeoAuditItem, unknown>[] = [
    {
      accessorKey: "page_url",
      header: "Audited URL",
      cell: ({ row }) => {
        const a = row.original;
        return (
          <VStack gap={1} maxWidth={320}>
            <Text type="label" maxLines={1}>
              {a.page_url}
            </Text>
            <HStack gap={1.5} align="center" wrap="wrap">
              <Badge
                variant={a.audit_type === "sitemap_parity" ? "warning" : "neutral"}
                label={a.audit_type === "sitemap_parity" ? "Sitemap Parity" : `HTTP ${a.http_status}`}
              />
              {a.is_noindex && <Badge variant="neutral" label="noindex" />}
              {a.cwv_lcp_ms != null && (
                <Badge
                  variant={a.cwv_lcp_ms <= 2500 ? "success" : a.cwv_lcp_ms <= 4000 ? "warning" : "error"}
                  label={`LCP ${Math.round(a.cwv_lcp_ms)}ms`}
                />
              )}
              {a.spa_hydration_json?.rendered && (
                <Badge
                  variant={
                    a.spa_hydration_json.canonical_drift || a.spa_hydration_json.noindex_drift
                      ? "error"
                      : "info"
                  }
                  label="SPA"
                />
              )}
              {a.detected_schemas.slice(0, 2).map((s) => (
                <Badge key={s} variant="info" label={s} />
              ))}
            </HStack>
          </VStack>
        );
      },
    },
    {
      accessorKey: "overall_score",
      header: "Overall",
      cell: ({ row }) => <ScoreBar score={row.original.overall_score} label="Overall score" />,
    },
    {
      accessorKey: "geo_score",
      header: "GEO (5-Pillar)",
      cell: ({ row }) => <ScoreBar score={row.original.geo_score} label="GEO score" />,
    },
    {
      id: "pillars_mini",
      header: "Tech / On-Page / Schema",
      cell: ({ row }) => {
        const a = row.original;
        return (
          <Text type="code" color="secondary" hasTabularNumbers>
            {a.technical_score} / {a.onpage_score} / {a.schema_score}
          </Text>
        );
      },
    },
    {
      id: "issues",
      header: "Findings",
      cell: ({ row }) => {
        const a = row.original;
        if (a.issues_count_critical === 0 && a.issues_count_high === 0) {
          return <StatusIndicator variant="success" text="Clean" />;
        }
        return (
          <HStack gap={1.5} align="center" wrap="nowrap">
            {a.issues_count_critical > 0 && (
              <Badge variant="error" label={`${a.issues_count_critical} critical`} />
            )}
            {a.issues_count_high > 0 && (
              <Badge variant="warning" label={`${a.issues_count_high} high`} />
            )}
          </HStack>
        );
      },
    },
    {
      accessorKey: "audited_at",
      header: "Audited",
      cell: ({ row }) => (
        <Text type="supporting" color="secondary" hasTabularNumbers>
          {formatTime(row.original.audited_at)}
        </Text>
      ),
    },
    {
      id: "action",
      header: "Action",
      cell: ({ row }) => (
        <div onClick={(e) => e.stopPropagation()}>
          <HStack justify="end" align="center" gap={1.5} wrap="nowrap">
            {row.original.linked_pr_id && (
              <Badge variant="info" label={`PR #${row.original.linked_pr_id}`} />
            )}
            <Button
              variant="secondary"
              size="sm"
              label="Inspect"
              onClick={() => void openDetail(row.original.id)}
            />
          </HStack>
        </div>
      ),
    },
  ];

  const geoChartData = selectedAudit?.geo_breakdown?.pillars
    ? [
        { pillar: "Citability", score: selectedAudit.geo_breakdown.pillars.citability },
        { pillar: "Readability", score: selectedAudit.geo_breakdown.pillars.structural_readability },
        { pillar: "E-E-A-T", score: selectedAudit.geo_breakdown.pillars.authority_eeat },
        { pillar: "Multi-Modal", score: selectedAudit.geo_breakdown.pillars.multi_modal },
        { pillar: "AI Access", score: selectedAudit.geo_breakdown.pillars.technical_ai_access },
      ]
    : [];

  const studioActions = (
    <HStack gap={2} align="center" wrap="wrap">
      {mode === "all" && (
        <TabList
          value={auditTypeFilter}
          onChange={(v) => setAuditTypeFilter(v as "all" | "page" | "sitemap_parity")}
          size="sm"
        >
          <Tab value="all" label="All" />
          <Tab value="page" label="Page Audits" />
          <Tab value="sitemap_parity" label="Sitemap Parity" />
        </TabList>
      )}
      <Button
        variant={onlyCritical ? "primary" : "secondary"}
        size="sm"
        label={onlyCritical ? "Showing Critical Only" : "Filter: Critical Only"}
        onClick={() => setOnlyCritical((v) => !v)}
      />
      <Button
        variant={mode === "parity" ? "primary" : "secondary"}
        size="sm"
        isLoading={runningParity}
        isDisabled={runningParity || running}
        icon={<Globe className="w-3.5 h-3.5" />}
        label="Run Sitemap Parity Audit"
        onClick={() => void handleRunSitemapParity()}
      />
      {mode !== "parity" && (
        <Button
          variant="secondary"
          size="sm"
          isLoading={running}
          isDisabled={running || runningParity}
          icon={<Play className="w-3.5 h-3.5" />}
          label="Run Top-5 Batch"
          onClick={() => void handleRunBatch()}
        />
      )}
      <Button
        variant="ghost"
        size="sm"
        isIconOnly
        label="Refresh audits"
        icon={<RefreshCw className="w-3.5 h-3.5" />}
        onClick={() => void loadAudits()}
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
                <Heading level={1}>SEO &amp; GEO Audit Studio</Heading>
                <Text type="supporting" color="secondary">
                  claude-seo v2.5.0 · 5-Pillar GEO scoring, AI crawler matrix, and GitHub Auto-PR diffs
                </Text>
              </VStack>
              {studioActions}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={5}>
            {embedded && <HStack justify="end">{studioActions}</HStack>}
            {/* Bento KPI Header */}
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Avg Overall SEO Score
                  </Text>
                  <Text type="display-2" weight="bold" hasTabularNumbers>
                    {summary.avg_overall_score}
                  </Text>
                  <Text type="supporting" color="secondary">
                    {summary.total_audits} page audits stored
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Avg 5-Pillar GEO Score
                  </Text>
                  <Text type="display-2" weight="bold" hasTabularNumbers>
                    {summary.avg_geo_score}
                  </Text>
                  <Text type="supporting" color="secondary">
                    AI Overviews / ChatGPT / Perplexity
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    Critical Issues
                  </Text>
                  <Text
                    type="display-2"
                    weight="bold"
                    color={summary.total_critical > 0 ? "accent" : "primary"}
                    hasTabularNumbers
                  >
                    {summary.total_critical}
                  </Text>
                  <Text type="supporting" color="secondary">
                    Auto-filed to Bugs &amp; PRs
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    High Severity Findings
                  </Text>
                  <Text
                    type="display-2"
                    weight="bold"
                    color="primary"
                    hasTabularNumbers
                  >
                    {summary.total_high}
                  </Text>
                  <Text type="supporting" color="secondary">
                    Meta, Schema &amp; AI Crawler blocks
                  </Text>
                </VStack>
              </Card>
            </div>

            {/* Live Audit Runner */}
            <Card padding={5} elevation="low">
              <VStack gap={3}>
                <Heading level={3}>Run Live Audit</Heading>
                <form onSubmit={(e) => void handleRunSingle(e)}>
                  <HStack gap={3} align="center" wrap="wrap">
                    <div style={{ flex: "1 1 300px" }}>
                      <TextInput
                        type="url"
                        label="Target Page URL"
                        isLabelHidden
                        isRequired
                        value={urlInput}
                        onChange={(val) => setUrlInput(val)}
                        placeholder="https://toolbox24.org/torque-converter"
                      />
                    </div>
                    <CheckboxInput
                      label="Lychee Internal Links"
                      value={checkLinks}
                      onChange={(checked) => setCheckLinks(checked)}
                    />
                    <CheckboxInput
                      label="Headless SPA Check"
                      value={checkSpa}
                      onChange={(checked) => setCheckSpa(checked)}
                    />
                    <CheckboxInput
                      label="Core Web Vitals (PSI)"
                      value={fetchCwv}
                      onChange={(checked) => setFetchCwv(checked)}
                    />
                    <CheckboxInput
                      label="Bypass 24h Cache"
                      value={forceRun}
                      onChange={(checked) => setForceRun(checked)}
                    />
                    <Button
                      type="submit"
                      variant="primary"
                      isLoading={running}
                      isDisabled={running}
                      icon={<Sparkles className="w-3.5 h-3.5" />}
                      label={running ? "Auditing..." : "Audit URL"}
                    />
                  </HStack>
                </form>
              </VStack>
            </Card>

            {/* Audit Results Table */}
            <Card padding={5} elevation="low">
              <VStack gap={4}>
                <Heading level={3}>Audit Results</Heading>
                {loading ? (
                  <LoadingState text="Loading SEO & GEO audit history..." />
                ) : (
                  <DataTable
                    data={audits}
                    columns={columns}
                    searchPlaceholder="Filter by audited URL..."
                    onRowClick={(row) => void openDetail(row.id)}
                    emptyMessage="No audits run yet. Audit a URL or run a top-opportunity batch above."
                  />
                )}
              </VStack>
            </Card>
          </VStack>

          {/* Slide-over Audit Inspector Drawer */}
          <Sheet
            open={Boolean(selectedAudit)}
            onOpenChange={(open) => {
              if (!open) setSelectedAudit(null);
            }}
            title={selectedAudit ? selectedAudit.page_url : "Audit Details"}
            subtitle={
              selectedAudit
                ? `Overall ${selectedAudit.overall_score} · GEO ${selectedAudit.geo_score} · Tech ${selectedAudit.technical_score} · On-Page ${selectedAudit.onpage_score} · Schema ${selectedAudit.schema_score}`
                : undefined
            }
          >
            {loadingDetail && <LoadingState text="Loading audit breakdown..." />}
            {selectedAudit && !loadingDetail && (
              <VStack gap={4}>
                <HStack justify="between" align="center" gap={2} wrap="wrap">
                  <HStack gap={2} align="center" wrap="wrap">
                    <Link href={selectedAudit.page_url} isExternalLink>
                      Open Live Page
                    </Link>
                    {selectedAudit.geo_breakdown.anti_gaming_clean === false ? (
                      <Badge variant="error" label="Anti-Gaming Flag" />
                    ) : (
                      <Badge variant="success" label="Anti-Gaming Clean" />
                    )}
                  </HStack>
                  <Button
                    variant="primary"
                    size="sm"
                    icon={<GitPullRequest className="w-3.5 h-3.5" />}
                    label="Preview Diff & Create Fix PR"
                    onClick={() => void handlePreviewPr()}
                  />
                </HStack>

                <Divider />

                {/* Sitemap Parity Dedicated View OR Page Audit CWV / SPA / GEO */}
                {selectedAudit.audit_type === "sitemap_parity" ? (
                  <Card padding={4} elevation="none">
                    <VStack gap={3}>
                      <HStack justify="between" align="center" wrap="wrap">
                        <HStack gap={1.5} align="center">
                          <Globe className="w-4 h-4" />
                          <Heading level={4}>Sitemap.xml &amp; Catalog Index-Parity Summary</Heading>
                        </HStack>
                        <Badge
                          variant={selectedAudit.technical_score >= 85 ? "success" : "warning"}
                          label={`Parity Tech Score: ${selectedAudit.technical_score}`}
                        />
                      </HStack>
                      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                        <Section variant="muted" padding={3}>
                          <Text type="supporting" color="secondary">Catalog Indexable</Text>
                          <Text type="large" weight="bold" hasTabularNumbers>
                            {selectedAudit.geo_breakdown.catalog_indexable_total ?? 0}
                          </Text>
                        </Section>
                        <Section variant="muted" padding={3}>
                          <Text type="supporting" color="secondary">Sitemap URLs</Text>
                          <Text type="large" weight="bold" hasTabularNumbers>
                            {selectedAudit.geo_breakdown.sitemap_urls_total ?? 0}
                          </Text>
                        </Section>
                        <Section variant="muted" padding={3}>
                          <Text type="supporting" color="secondary">Missing Indexables</Text>
                          <Text type="large" weight="bold" hasTabularNumbers>
                            {selectedAudit.geo_breakdown.missing_from_sitemap_count ?? 0}
                          </Text>
                        </Section>
                        <Section variant="muted" padding={3}>
                          <Text type="supporting" color="secondary">Non-Indexable Leaks</Text>
                          <Text type="large" weight="bold" hasTabularNumbers>
                            {selectedAudit.geo_breakdown.confirmed_non_indexable_leaks_count ?? 0}
                          </Text>
                        </Section>
                      </div>
                      <HStack gap={2} wrap="wrap">
                        <Badge
                          variant={(selectedAudit.geo_breakdown.redirect_urls?.length ?? 0) > 0 ? "warning" : "success"}
                          label={`3xx Redirects: ${selectedAudit.geo_breakdown.redirect_urls?.length ?? 0}`}
                        />
                        <Badge
                          variant={(selectedAudit.geo_breakdown.error_urls?.length ?? 0) > 0 ? "error" : "success"}
                          label={`4xx/5xx Errors: ${selectedAudit.geo_breakdown.error_urls?.length ?? 0}`}
                        />
                        <Badge
                          variant={(selectedAudit.geo_breakdown.non_self_canonical_urls?.length ?? 0) > 0 ? "warning" : "success"}
                          label={`Non-Self Canonical: ${selectedAudit.geo_breakdown.non_self_canonical_urls?.length ?? 0}`}
                        />
                        <Badge
                          variant={(selectedAudit.geo_breakdown.accidental_noindex_urls?.length ?? 0) > 0 ? "error" : "success"}
                          label={`Bulk Noindex Leaks: ${selectedAudit.geo_breakdown.accidental_noindex_urls?.length ?? 0}`}
                        />
                      </HStack>
                      {(selectedAudit.geo_breakdown.missing_from_sitemap_sample?.length ?? 0) > 0 && (
                        <VStack gap={1}>
                          <Text type="label">Sample Missing Indexable URLs</Text>
                          <CodeBlock
                            code={(selectedAudit.geo_breakdown.missing_from_sitemap_sample ?? []).join("\n")}
                            width="100%"
                            maxHeight={140}
                          />
                        </VStack>
                      )}
                      {(selectedAudit.geo_breakdown.confirmed_non_indexable_leaks_sample?.length ?? 0) > 0 && (
                        <VStack gap={1}>
                          <Text type="label">Confirmed Non-Indexable Leaks in Sitemap</Text>
                          <CodeBlock
                            code={(selectedAudit.geo_breakdown.confirmed_non_indexable_leaks_sample ?? []).join("\n")}
                            width="100%"
                            maxHeight={140}
                          />
                        </VStack>
                      )}
                    </VStack>
                  </Card>
                ) : (
                  <>
                    {/* Core Web Vitals & Redirect / Hreflang Telemetry */}
                    {(selectedAudit.cwv_source ||
                      (selectedAudit.geo_breakdown.redirect_chain?.length ?? 0) > 0 ||
                      (selectedAudit.geo_breakdown.hreflang?.count ?? 0) > 0) && (
                      <Card padding={4} elevation="none">
                        <VStack gap={2}>
                          <HStack justify="between" align="center" wrap="wrap">
                            <HStack gap={1.5} align="center">
                              <Gauge className="w-4 h-4" />
                              <Heading level={4}>Core Web Vitals, Redirects &amp; Hreflang</Heading>
                            </HStack>
                            {selectedAudit.cwv_source && (
                              <Badge
                                variant={selectedAudit.cwv_source === "crux_field" ? "success" : "info"}
                                label={
                                  selectedAudit.cwv_source === "crux_field"
                                    ? "CrUX Field Data"
                                    : "PSI Lab Telemetry"
                                }
                              />
                            )}
                          </HStack>
                          <HStack gap={2} wrap="wrap">
                            {selectedAudit.cwv_lcp_ms != null && (
                              <Badge
                                variant={
                                  selectedAudit.cwv_lcp_ms <= 2500
                                    ? "success"
                                    : selectedAudit.cwv_lcp_ms <= 4000
                                    ? "warning"
                                    : "error"
                                }
                                label={`LCP: ${Math.round(selectedAudit.cwv_lcp_ms)} ms`}
                              />
                            )}
                            {selectedAudit.cwv_inp_ms != null && (
                              <Badge
                                variant={
                                  selectedAudit.cwv_inp_ms <= 200
                                    ? "success"
                                    : selectedAudit.cwv_inp_ms <= 500
                                    ? "warning"
                                    : "error"
                                }
                                label={`INP: ${Math.round(selectedAudit.cwv_inp_ms)} ms`}
                              />
                            )}
                            {selectedAudit.cwv_cls != null && (
                              <Badge
                                variant={
                                  selectedAudit.cwv_cls <= 0.1
                                    ? "success"
                                    : selectedAudit.cwv_cls <= 0.25
                                    ? "warning"
                                    : "error"
                                }
                                label={`CLS: ${selectedAudit.cwv_cls.toFixed(3)}`}
                              />
                            )}
                            {selectedAudit.cwv_performance_score != null && (
                              <Badge
                                variant={selectedAudit.cwv_performance_score >= 90 ? "success" : "warning"}
                                label={`Perf: ${selectedAudit.cwv_performance_score}/100`}
                              />
                            )}
                            {(selectedAudit.geo_breakdown.redirect_chain?.length ?? 0) > 0 && (
                              <Badge
                                variant="warning"
                                label={`Redirects: ${selectedAudit.geo_breakdown.redirect_chain?.length} hop(s)`}
                              />
                            )}
                            {(selectedAudit.geo_breakdown.hreflang?.count ?? 0) > 0 && (
                              <Badge
                                variant={
                                  (selectedAudit.geo_breakdown.hreflang?.invalid_codes?.length ?? 0) > 0
                                    ? "error"
                                    : "info"
                                }
                                label={`Hreflang: ${selectedAudit.geo_breakdown.hreflang?.count} locales`}
                              />
                            )}
                          </HStack>
                        </VStack>
                      </Card>
                    )}

                    {/* Pre-JS vs Post-JS Hydration Diff */}
                    {selectedAudit.spa_hydration_json?.rendered && (
                      <Card padding={4} elevation="none">
                        <VStack gap={2}>
                          <Heading level={4}>Pre-JS SSR vs. Post-JS SPA Hydration Diff</Heading>
                          <Table density="compact" dividers="rows">
                            <TableHeader>
                              <TableRow isHeaderRow>
                                <TableHeaderCell>Signal</TableHeaderCell>
                                <TableHeaderCell>Wave 1 SSR</TableHeaderCell>
                                <TableHeaderCell>Post-JS Hydrated</TableHeaderCell>
                              </TableRow>
                            </TableHeader>
                            <TableBody>
                              <TableRow>
                                <TableCell><Text type="label">Canonical</Text></TableCell>
                                <TableCell><Text type="code">{selectedAudit.spa_hydration_json.pre_js_canonical ?? "-"}</Text></TableCell>
                                <TableCell><Text type="code">{selectedAudit.spa_hydration_json.post_js_canonical ?? "-"}</Text></TableCell>
                              </TableRow>
                              <TableRow>
                                <TableCell><Text type="label">Noindex</Text></TableCell>
                                <TableCell><Text type="code">{String(Boolean(selectedAudit.spa_hydration_json.pre_js_noindex))}</Text></TableCell>
                                <TableCell><Text type="code">{String(Boolean(selectedAudit.spa_hydration_json.post_js_noindex))}</Text></TableCell>
                              </TableRow>
                              <TableRow>
                                <TableCell><Text type="label">JSON-LD</Text></TableCell>
                                <TableCell><Text type="code">{(selectedAudit.spa_hydration_json.pre_js_schemas ?? []).join(", ") || "none"}</Text></TableCell>
                                <TableCell><Text type="code">{(selectedAudit.spa_hydration_json.post_js_schemas ?? []).join(", ") || "none"}</Text></TableCell>
                              </TableRow>
                              <TableRow>
                                <TableCell><Text type="label">Words</Text></TableCell>
                                <TableCell><Text type="code" hasTabularNumbers>{selectedAudit.spa_hydration_json.pre_js_word_count ?? 0}</Text></TableCell>
                                <TableCell><Text type="code" hasTabularNumbers>{selectedAudit.spa_hydration_json.post_js_word_count ?? 0}</Text></TableCell>
                              </TableRow>
                            </TableBody>
                          </Table>
                        </VStack>
                      </Card>
                    )}

                    {/* 5-Pillar GEO BarChart */}
                    {geoChartData.length > 0 && (
                      <Section variant="muted" padding={4}>
                        <VStack gap={2}>
                          <Heading level={4}>5-Pillar GEO Breakdown</Heading>
                          <div className="h-60 min-h-60 w-full">
                            <ResponsiveContainer width="100%" height={232}>
                              <BarChart data={geoChartData} margin={{ top: 8, right: 12, left: -18, bottom: 4 }}>
                                <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                                <XAxis dataKey="pillar" tick={{ fontSize: 11 }} />
                                <YAxis domain={[0, 100]} tick={{ fontSize: 11 }} />
                                <Tooltip />
                                <Bar dataKey="score" fill="var(--color-accent, #18181b)" radius={[6, 6, 0, 0]} />
                              </BarChart>
                            </ResponsiveContainer>
                          </div>
                        </VStack>
                      </Section>
                    )}
                  </>
                )}

                {/* AI Crawler Access Matrix */}
                {selectedAudit.geo_breakdown.crawler_access && (
                  <Card padding={4} elevation="none">
                    <VStack gap={3}>
                      <HStack justify="between" align="center" gap={2} wrap="wrap">
                        <HStack gap={1.5} align="center">
                          <Bot className="w-4 h-4" />
                          <Heading level={4}>AI Search vs. Training Crawler Matrix</Heading>
                        </HStack>
                        <Badge
                          variant={selectedAudit.geo_breakdown.llms_txt_present ? "success" : "neutral"}
                          label={
                            selectedAudit.geo_breakdown.llms_txt_present
                              ? "/llms.txt: Present"
                              : "/llms.txt: Missing (Non-Google Standard)"
                          }
                        />
                      </HStack>

                      <div className="grid sm:grid-cols-2 gap-3">
                        <VStack gap={1.5}>
                          <Text type="supporting" color="secondary">
                            AI Search-Citability Bots (Evaluated for GEO)
                          </Text>
                          <HStack gap={1.5} wrap="wrap">
                            {Object.entries(
                              selectedAudit.geo_breakdown.crawler_access.search_citability
                            ).map(([bot, ok]) => (
                              <Badge
                                key={bot}
                                variant={ok ? "success" : "error"}
                                label={`${bot}: ${ok ? "Allow" : "Blocked"}`}
                              />
                            ))}
                          </HStack>
                        </VStack>

                        <VStack gap={1.5}>
                          <Text type="supporting" color="secondary">
                            AI Training Bots (Independent Preference)
                          </Text>
                          <HStack gap={1.5} wrap="wrap">
                            {Object.entries(selectedAudit.geo_breakdown.crawler_access.training).map(
                              ([bot, ok]) => (
                                <Badge
                                  key={bot}
                                  variant="neutral"
                                  label={`${bot}: ${ok ? "Allow" : "Blocked"}`}
                                />
                              )
                            )}
                          </HStack>
                        </VStack>
                      </div>
                    </VStack>
                  </Card>
                )}

                {/* Findings List */}
                <VStack gap={2}>
                  <Heading level={4}>Findings ({selectedAudit.issues?.length ?? 0})</Heading>
                  {(selectedAudit.issues ?? []).map((iss) => (
                    <Card key={iss.id} padding={3} elevation="none">
                      <VStack gap={1.5}>
                        <HStack justify="between" align="center" gap={2} wrap="wrap">
                          <HStack gap={2} align="center" wrap="wrap">
                            <StatusBadge status={iss.severity} />
                            <Text type="label">{iss.title}</Text>
                          </HStack>
                          <HStack gap={1.5} align="center" wrap="wrap">
                            <Text type="code" color="secondary">
                              {iss.rule_id}
                            </Text>
                            {iss.auto_fixable && <Badge variant="info" label="auto-fixable" />}
                            {iss.remediation_artifact_path && (
                              <Badge variant="success" label={iss.remediation_artifact_path} />
                            )}
                            {iss.bug_report_id && (
                              <Badge variant="warning" label={`Bug #${iss.bug_report_id}`} />
                            )}
                          </HStack>
                        </HStack>
                        <Text type="supporting" color="secondary">
                          {iss.evidence}
                        </Text>
                        <Text type="supporting">
                          Fix: {iss.recommended_fix}
                        </Text>
                      </VStack>
                    </Card>
                  ))}
                </VStack>
              </VStack>
            )}
          </Sheet>

          {/* Diff & Fix PR Modal */}
          <Dialog
            isOpen={prModalOpen}
            onOpenChange={setPrModalOpen}
            width={760}
            maxHeight="88dvh"
            padding={0}
          >
            <Layout
              height="auto"
              header={
                <DialogHeader
                  title="SEO/GEO Fix PR Preview & Remediation Payload"
                  subtitle="Inspect synthesized root AI/robots diffs and AltumCode PHP / tools_content_custom proposals before opening a draft PR."
                  onOpenChange={setPrModalOpen}
                  hasDivider
                />
              }
              content={
                <LayoutContent padding={4}>
                  {prBusy && !prPreview ? (
                    <LoadingState text="Synthesizing git worktree diff & proposals..." />
                  ) : prPreview ? (
                    <VStack gap={4}>
                      {prPreview.message && (
                        <Banner
                          status="warning"
                          container="card"
                          icon={<AlertTriangle className="w-4 h-4" />}
                          title="Remediation Notice"
                          description={prPreview.message}
                        />
                      )}

                      {(prPreview.patch_result?.diff || prPreview.operations.length > 0) && (
                        <VStack gap={2}>
                          <HStack justify="between" align="center" wrap="wrap">
                            <Text type="label">
                              {prPreview.patch_result?.branch
                                ? `Git Worktree Changes (${prPreview.patch_result.branch})`
                                : "Synthesized Migration & Root File Operations"}
                            </Text>
                            <TabList value={prPreviewTab} onChange={setPrPreviewTab} size="sm">
                              {prPreview.patch_result?.diff && <Tab value="diff" label="Unified Diff" />}
                              {prPreview.operations.some((o) => o.relative_path?.endsWith(".sql")) && (
                                <Tab value="sql" label="SQL Migration" />
                              )}
                              {prPreview.operations.some((o) => o.relative_path?.endsWith(".json")) && (
                                <Tab value="json" label="JSON Seed" />
                              )}
                            </TabList>
                          </HStack>

                          {prPreviewTab === "diff" && prPreview.patch_result?.diff && (
                            <CodeBlock
                              code={prPreview.patch_result.diff}
                              isDiff
                              hasCopyButton
                              width="100%"
                              maxHeight={260}
                            />
                          )}
                          {prPreviewTab === "sql" &&
                            prPreview.operations
                              .filter((o) => o.relative_path?.endsWith(".sql"))
                              .map((op) => (
                                <CodeBlock
                                  key={op.relative_path}
                                  title={op.relative_path}
                                  code={op.content ?? ""}
                                  language="sql"
                                  hasCopyButton
                                  width="100%"
                                  maxHeight={260}
                                />
                              ))}
                          {prPreviewTab === "json" &&
                            prPreview.operations
                              .filter((o) => o.relative_path?.endsWith(".json"))
                              .map((op) => (
                                <CodeBlock
                                  key={op.relative_path}
                                  title={op.relative_path}
                                  code={op.content ?? ""}
                                  language="json"
                                  hasCopyButton
                                  width="100%"
                                  maxHeight={260}
                                />
                              ))}
                        </VStack>
                      )}

                      {prPreview.patch_result?.pr_url && (
                        <Banner
                          status="success"
                          container="card"
                          title="Draft GitHub PR Opened"
                          description="Review and merge in your repository."
                          endContent={
                            <Link href={prPreview.patch_result.pr_url} isExternalLink>
                              Open PR
                            </Link>
                          }
                        />
                      )}

                      {prPreview.remediation_proposals.length > 0 && (
                        <VStack gap={2}>
                          <HStack gap={1.5} align="center">
                            <ShieldAlert className="w-4 h-4" />
                            <Heading level={4}>
                              DB / PHP Content Remediation Proposals
                            </Heading>
                          </HStack>
                          {prPreview.remediation_proposals.map((p, idx) => (
                            <Card key={`${p.rule_id}-${idx}`} padding={3} elevation="none">
                              <VStack gap={2}>
                                <HStack justify="between" align="center" wrap="wrap">
                                  <Text type="label">{p.title}</Text>
                                  <Badge variant="neutral" label={p.target_surface} />
                                </HStack>
                                <Text type="supporting" color="secondary">
                                  {p.recommended_fix}
                                </Text>
                                {p.suggested_meta_description && (
                                  <CodeBlock
                                    code={p.suggested_meta_description}
                                    title="Suggested Meta Description"
                                    hasCopyButton
                                    width="100%"
                                  />
                                )}
                                {p.suggested_json_ld && (
                                  <CodeBlock
                                    code={JSON.stringify(p.suggested_json_ld, null, 2)}
                                    language="json"
                                    title="Suggested JSON-LD"
                                    hasCopyButton
                                    width="100%"
                                  />
                                )}
                              </VStack>
                            </Card>
                          ))}
                        </VStack>
                      )}
                    </VStack>
                  ) : null}
                </LayoutContent>
              }
              footer={
                <LayoutFooter hasDivider>
                  <HStack justify="end" gap={2}>
                    <Button
                      variant="secondary"
                      label="Close"
                      onClick={() => setPrModalOpen(false)}
                    />
                    {prPreview && prPreview.operations.length > 0 && prPreview.dry_run && (
                      <Button
                        variant="primary"
                        isLoading={prBusy}
                        isDisabled={prBusy}
                        icon={<GitPullRequest className="w-3.5 h-3.5" />}
                        label={prBusy ? "Creating PR..." : "Create Draft GitHub PR"}
                        onClick={() => void handleCreateLivePr()}
                      />
                    )}
                  </HStack>
                </LayoutFooter>
              }
            />
          </Dialog>
        </LayoutContent>
      }
    />
  );
}
