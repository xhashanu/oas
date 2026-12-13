import { useCallback, useEffect, useState } from "react";
import { RefreshCw, Search, Send, Sparkles, Zap } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Heading } from "@astryxdesign/core/Heading";
import { Link } from "@astryxdesign/core/Link";
import { HStack, StackItem, VStack } from "@astryxdesign/core/Stack";
import { Switch } from "@astryxdesign/core/Switch";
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
  IndexNowResponse,
  KeywordIdeaItem,
  KeywordResearchResponse,
  KeywordStatusResponse,
} from "../api/client";

export function KeywordResearchView({
  onNavigate,
  onNotify,
}: {
  onNavigate: (tab: string) => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [status, setStatus] = useState<KeywordStatusResponse | null>(null);
  const [seedsInput, setSeedsInput] = useState("");
  const [pageUrlInput, setPageUrlInput] = useState("");
  const [includeSerp, setIncludeSerp] = useState(false);
  const [loading, setLoading] = useState(false);
  const [research, setResearch] = useState<KeywordResearchResponse | null>(null);

  const [indexUrlsInput, setIndexUrlsInput] = useState("");
  const [indexingBusy, setIndexingBusy] = useState(false);
  const [indexResult, setIndexResult] = useState<IndexNowResponse | null>(null);

  const [queueBusy, setQueueBusy] = useState(false);

  const loadStatus = useCallback(async () => {
    try {
      const s = await api.getKeywordStatus();
      setStatus(s);
    } catch {
      // Ignore initial status error
    }
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  const handleResearch = async () => {
    const seeds = seedsInput
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const pageUrl = pageUrlInput.trim() || null;
    if (seeds.length === 0 && !pageUrl) {
      onNotify("Enter at least one seed keyword or target page URL.", "error");
      return;
    }
    setLoading(true);
    try {
      const res = await api.researchKeywords({
        seed_keywords: seeds,
        page_url: pageUrl,
        include_serp: includeSerp,
        limit: 40,
      });
      setResearch(res);
      void loadStatus();
      onNotify(
        `Found ${res.total} keywords (${res.low_hanging_count} low-hanging fruits).`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Keyword research failed", "error");
    } finally {
      setLoading(false);
    }
  };

  const handleQueueKeywords = async (
    items: KeywordIdeaItem[],
    delegateTo: "sage" | "scout" | null = "scout"
  ) => {
    if (items.length === 0) return;
    setQueueBusy(true);
    try {
      const res = await api.queueKeywordsForAgent({
        keywords: items,
        delegate_to_agent: delegateTo,
      });
      onNotify(
        `Queued ${res.count} keywords into Shared Context${delegateTo ? ` & delegated to ${delegateTo}` : ""}.`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to queue keywords", "error");
    } finally {
      setQueueBusy(false);
    }
  };

  const handleIndexNow = async (urlsOverride?: string[]) => {
    const urls =
      urlsOverride ??
      indexUrlsInput
        .split(/\r?\n|,/)
        .map((u) => u.trim())
        .filter(Boolean);
    if (urls.length === 0) {
      onNotify("Enter at least one URL to inspect & index.", "error");
      return;
    }
    setIndexingBusy(true);
    try {
      const res = await api.indexUrlsNow({
        urls,
        request_indexing: true,
        inspect_first: true,
      });
      setIndexResult(res);
      void loadStatus();
      onNotify(`Submitted ${res.submitted}/${res.total} URLs to Google Indexing API.`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Indexing request failed", "error");
    } finally {
      setIndexingBusy(false);
    }
  };

  const lowHangingItems = (research?.keywords ?? []).filter((k) => k.is_low_hanging);

  return (
    <VStack gap={4}>
      {status && (!status.keyword_planner.configured || !status.keyword_planner.has_oauth_scope) && (
        <Banner
          status="warning"
          container="card"
          title="Google Keyword Planner / Indexing Setup"
          description={
            !status.keyword_planner.configured
              ? "Set OAS_GOOGLE_ADS_DEVELOPER_TOKEN and OAS_GOOGLE_ADS_CUSTOMER_ID in .env to enable Google Keyword Planner."
              : "Re-authorize your Google Workspace Ops account in Settings to grant the Google Ads (adwords) & Indexing API scopes."
          }
        >
          <Link onClick={() => onNavigate("settings?tile=workspaces")}>
            Open Email Accounts
          </Link>
        </Banner>
      )}

      <HStack gap={2} wrap="wrap" align="center" justify="between">
        <HStack gap={2} wrap="wrap">
          <Badge
            variant={status?.keyword_planner.configured ? "success" : "neutral"}
            label={`Keyword Planner: ${
              status?.keyword_planner.configured
                ? `${status.keyword_planner.used_today}/${status.keyword_planner.daily_limit} PT`
                : "Not Configured"
            }`}
          />
          <Badge
            variant={status?.indexing_api.has_oauth_scope ? "success" : "neutral"}
            label={`Indexing API: ${
              status?.indexing_api.has_oauth_scope
                ? `${status.indexing_api.used_today}/${status.indexing_api.daily_limit} PT`
                : "Scope Needed"
            }`}
          />
          <Badge
            variant={status?.google_cse.configured ? "info" : "neutral"}
            label={`Google SERP (CSE): ${
              status?.google_cse.configured
                ? `${status.google_cse.used_today}/${status.google_cse.daily_limit} PT`
                : "Not Configured"
            }`}
          />
        </HStack>
        <Button
          size="sm"
          variant="secondary"
          label="Refresh Quotas"
          icon={<RefreshCw size={14} />}
          onClick={() => void loadStatus()}
        />
      </HStack>

      <Card padding={5} elevation="low">
        <VStack gap={4}>
          <VStack gap={0.5}>
            <Heading level={3}>Google Keyword Planner — High-Volume &amp; Low-Hanging Fruits</Heading>
            <Text type="supporting" color="secondary">
              Pulls monthly search volume, competition index, and CPC from Google Ads Keyword Planner, cross-referenced with GSC striking-distance positions and Google CSE SERP weakness.
            </Text>
          </VStack>

          <HStack gap={3} wrap="wrap" align="end">
            <StackItem size="fill" className="min-w-64">
              <TextInput
                label="Seed Keywords (comma-separated)"
                value={seedsInput}
                onChange={setSeedsInput}
                placeholder="e.g. pdf to word, json formatter, image compressor"
              />
            </StackItem>
            <StackItem size="fill" className="min-w-60">
              <TextInput
                label="Target Page URL (optional)"
                value={pageUrlInput}
                onChange={setPageUrlInput}
                placeholder="https://toolbox24.org/tools/..."
              />
            </StackItem>
            <HStack gap={2} align="center">
              <Switch
                value={includeSerp}
                onChange={setIncludeSerp}
                label="Check Google SERP"
              />
              <Button
                variant="primary"
                label={loading ? "Researching..." : "Find Keywords"}
                icon={<Search size={15} />}
                isDisabled={loading}
                onClick={() => void handleResearch()}
              />
            </HStack>
          </HStack>

          {research && research.keywords.length > 0 && (
            <VStack gap={3}>
              <HStack justify="between" align="center" wrap="wrap" gap={2}>
                <Text type="supporting" color="secondary">
                  Showing {research.keywords.length} keywords · {research.low_hanging_count} low-hanging fruits (score ≥ 60)
                </Text>
                <HStack gap={2}>
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Queue Top Low-Hanging for Scout"
                    icon={<Sparkles size={14} />}
                    isDisabled={queueBusy || lowHangingItems.length === 0}
                    onClick={() => void handleQueueKeywords(lowHangingItems.slice(0, 10), "scout")}
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Send to Sage"
                    icon={<Send size={14} />}
                    isDisabled={queueBusy}
                    onClick={() => void handleQueueKeywords(research.keywords.slice(0, 10), "sage")}
                  />
                </HStack>
              </HStack>

              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHeaderCell>Keyword</TableHeaderCell>
                    <TableHeaderCell>Volume / mo</TableHeaderCell>
                    <TableHeaderCell>Competition</TableHeaderCell>
                    <TableHeaderCell>CPC Range</TableHeaderCell>
                    <TableHeaderCell>GSC Pos</TableHeaderCell>
                    <TableHeaderCell>Low-Hanging Score</TableHeaderCell>
                    <TableHeaderCell>Actions</TableHeaderCell>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {research.keywords.map((kw) => (
                    <TableRow key={kw.keyword}>
                      <TableCell>
                        <VStack gap={0.5}>
                          <Text weight="medium">{kw.keyword}</Text>
                          {kw.serp_competitors.length > 0 && (
                            <Text type="supporting" color="secondary">
                              Top SERP: {kw.serp_competitors.slice(0, 3).map((c) => c.domain).join(", ")}
                              {kw.weak_serp_slots > 0 ? ` (${kw.weak_serp_slots} weak)` : ""}
                            </Text>
                          )}
                        </VStack>
                      </TableCell>
                      <TableCell>{kw.avg_monthly_searches.toLocaleString()}</TableCell>
                      <TableCell>
                        <Badge
                          variant={
                            kw.competition === "LOW"
                              ? "success"
                              : kw.competition === "MEDIUM"
                              ? "warning"
                              : "neutral"
                          }
                          label={
                            kw.competition_index !== null
                              ? `${kw.competition} (${kw.competition_index})`
                              : kw.competition
                          }
                        />
                      </TableCell>
                      <TableCell>
                        {kw.low_top_of_page_bid !== null || kw.high_top_of_page_bid !== null
                          ? `$${kw.low_top_of_page_bid ?? 0} – $${kw.high_top_of_page_bid ?? 0}`
                          : "—"}
                      </TableCell>
                      <TableCell>
                        {kw.gsc_position !== null
                          ? `#${kw.gsc_position.toFixed(1)} (${kw.gsc_impressions} imp)`
                          : "Gap"}
                      </TableCell>
                      <TableCell>
                        <Badge
                          variant={kw.is_low_hanging ? "success" : "neutral"}
                          label={`${kw.low_hanging_score}/100`}
                        />
                      </TableCell>
                      <TableCell>
                        <HStack gap={1.5}>
                          <Button
                            size="sm"
                            variant="secondary"
                            label="Queue"
                            isDisabled={queueBusy}
                            onClick={() => void handleQueueKeywords([kw], "scout")}
                          />
                          {kw.gsc_page_url && (
                            <Button
                              size="sm"
                              variant="secondary"
                              label="Index Page"
                              isDisabled={indexingBusy}
                              onClick={() => void handleIndexNow([kw.gsc_page_url!])}
                            />
                          )}
                        </HStack>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </VStack>
          )}

          {research && research.keywords.length === 0 && (
            <EmptyState
              title="No Keyword Ideas Returned"
              description="Verify your Google Ads Developer Token, Customer ID, and OAuth adwords scope, or try broader seed keywords."
              isCompact
            />
          )}
        </VStack>
      </Card>

      <Card padding={5} elevation="low">
        <VStack gap={3}>
          <VStack gap={0.5}>
            <Heading level={3}>Fast Indexing (GSC Inspection + Google Indexing API v3)</Heading>
            <Text type="supporting" color="secondary">
              Inspect current index coverage and push URL_UPDATED notifications for canonical, indexable pages (200/day project quota; 24h per-URL dedup active). Note: Google officially scopes Indexing API v3 to JobPosting/BroadcastEvent pages; general pages also benefit from sitemaps and GSC inspection.
            </Text>
          </VStack>
          <HStack gap={3} align="end" wrap="wrap">
            <StackItem size="fill" className="min-w-80">
              <TextInput
                label="URLs (one per line or comma-separated, max 25)"
                value={indexUrlsInput}
                onChange={setIndexUrlsInput}
                placeholder="https://toolbox24.org/tools/pdf-to-word"
              />
            </StackItem>
            <Button
              variant="primary"
              label={indexingBusy ? "Submitting..." : "Inspect & Index ASAP"}
              icon={<Zap size={15} />}
              isDisabled={indexingBusy}
              onClick={() => void handleIndexNow()}
            />
          </HStack>

          {indexResult && (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>URL</TableHeaderCell>
                  <TableHeaderCell>GSC Verdict</TableHeaderCell>
                  <TableHeaderCell>Indexing API</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {indexResult.results.map((r) => (
                  <TableRow key={r.url}>
                    <TableCell>{r.url}</TableCell>
                    <TableCell>
                      {r.inspection?.index_verdict ?? "—"}
                      {r.inspection?.coverage_state ? ` (${r.inspection.coverage_state})` : ""}
                    </TableCell>
                    <TableCell>
                      {r.indexing ? (
                        <Badge variant="success" label={`Submitted (${r.indexing.type})`} />
                      ) : r.skipped_reason ? (
                        <Badge variant="warning" label={`Skipped: ${r.skipped_reason}`} />
                      ) : (
                        <Badge variant="error" label={r.error || "Failed"} />
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </VStack>
      </Card>
    </VStack>
  );
}
