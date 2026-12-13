import { useCallback, useEffect, useState } from "react";
import { ArrowRight, Compass, Play, RefreshCw, Search, Zap } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { api, BacklinkFunnelSummary, QueryItem } from "../api/client";
import { formatTime, LoadingState } from "../components/ui";
import { BacklinkFunnelsView } from "./BacklinkFunnelsView";
import { DraftsView } from "./DraftsView";
import { LiveBrowserIntent, LiveBrowserView } from "./LiveBrowserView";

export type BacklinkStudioSubtab = "pipeline" | "live_browser" | "drafts" | "discovery";

const MODE_OPTIONS = [
  { value: "broken_link", label: "Broken Link Replacement" },
  { value: "libguide", label: ".edu LibGuides Discovery" },
  { value: "brand_mention", label: "Unlinked Brand Mention" },
  { value: "competitor_resource", label: "Competitor Resource Lists" },
  { value: "topic_match", label: "Topic Context Match" },
];

const SOURCE_OPTIONS = [
  { value: "auto", label: "Auto (Search + Browser-Use Fallback)" },
  { value: "search", label: "Search Providers Only" },
  { value: "browser_use", label: "Browser-Use LLM Discovery" },
];

function DiscoveryRunnerPanel({
  onNotify,
  onNavigate,
  onDiscoveryComplete,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  onDiscoveryComplete: () => void;
}) {
  const [funnels, setFunnels] = useState<BacklinkFunnelSummary[]>([]);
  const [queries, setQueries] = useState<QueryItem[]>([]);
  const [loading, setLoading] = useState(true);

  // Funnel discovery state
  const [funnelKey, setFunnelKey] = useState("directory_launchpad");
  const [seedTopic, setSeedTopic] = useState("online converter utilities");
  const [toolSlug, setToolSlug] = useState("");
  const [source, setSource] = useState<"auto" | "search" | "browser_use">("auto");
  const [funnelLimit, setFunnelLimit] = useState(8);
  const [runningFunnel, setRunningFunnel] = useState(false);

  // Prospect/email discovery mode state
  const [mode, setMode] = useState("broken_link");
  const [modeTarget, setModeTarget] = useState("");
  const [modeLimit, setModeLimit] = useState(10);
  const [runningMode, setRunningMode] = useState(false);
  const [runningQueryId, setRunningQueryId] = useState<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [statsRes, qRes] = await Promise.all([
        api.getBacklinksStats(),
        api.listQueries(),
      ]);
      setFunnels(statsRes.funnels ?? []);
      setQueries(qRes.queries ?? []);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load discovery sources", "error");
    } finally {
      setLoading(false);
    }
  }, [onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

  const funnelOptions =
    funnels.length > 0
      ? funnels.map((f) => ({ value: f.funnel, label: f.label }))
      : [
          { value: "directory_launchpad", label: "Directories & Launchpads (Funnel 1)" },
          { value: "contact_form", label: "Contact Forms (Funnel 2)" },
          { value: "github_pr", label: "Awesome Lists & GitHub PRs (Funnel 3)" },
          { value: "brand_profile", label: "Brand Profiles" },
        ];

  const handleRunFunnelDiscover = async () => {
    setRunningFunnel(true);
    try {
      const res = await api.discoverBacklinkFunnel({
        funnel: funnelKey,
        seed_topic: seedTopic.trim() || "online converter utilities",
        tool_slug: toolSlug.trim() || undefined,
        discovery_source: source,
        limit: funnelLimit,
      });
      onNotify(
        `Discovered ${res.created} opportunity(ies) in ${res.funnel} (${res.deduplicated} deduplicated)`
      );
      onDiscoveryComplete();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Funnel discovery failed", "error");
    } finally {
      setRunningFunnel(false);
    }
  };

  const handleRunMode = async () => {
    setRunningMode(true);
    try {
      const res = await api.runDiscoveryMode({
        mode,
        target: modeTarget.trim() || null,
        limit: modeLimit,
        persist: true,
      });
      const created = Number(res.created ?? res.prospects_created ?? 0);
      onNotify(`Discovery mode "${mode}" completed (${created} new domain/prospect entries)`);
      onDiscoveryComplete();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Mode discovery failed", "error");
    } finally {
      setRunningMode(false);
    }
  };

  const handleRunSavedQuery = async (queryId: number) => {
    setRunningQueryId(queryId);
    try {
      const res = await api.runQueryNow(queryId);
      onNotify(`Queued discovery job #${res.job.id} for query #${queryId}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to run query", "error");
    } finally {
      setRunningQueryId(null);
    }
  };

  if (loading && funnels.length === 0) {
    return <LoadingState text="Loading discovery runners and saved query queue..." />;
  }

  return (
    <VStack gap={5}>
      <Grid columns={{ minWidth: 340, max: 2 }} gap={5}>
        {/* Multi-Funnel Discovery Runner */}
        <Card padding={5} elevation="low">
          <VStack gap={3}>
            <HStack justify="between" align="center">
              <HStack gap={2} align="center">
                <Icon icon={Compass} size="sm" />
                <Heading level={3}>10-Funnel Opportunity Discovery</Heading>
              </HStack>
              <Link onClick={() => onNavigate("settings?tile=brand-kit")}>
                <HStack gap={1} align="center">
                  <Text type="label">Edit Brand Kit</Text>
                  <Icon icon={ArrowRight} size="xsm" />
                </HStack>
              </Link>
            </HStack>
            <Divider />
            <FormLayout>
              <Selector
                label="Backlink Funnel"
                options={funnelOptions}
                value={funnelKey}
                onChange={(v) => setFunnelKey(v || "directory_launchpad")}
              />
              <TextInput
                label="Seed Topic / Niche Keywords"
                value={seedTopic}
                onChange={setSeedTopic}
                placeholder="online unit converter, developer utilities..."
              />
              <TextInput
                label="Target Tool Slug (optional)"
                value={toolSlug}
                onChange={setToolSlug}
                placeholder="json-formatter or length-converter"
              />
              <Grid columns={2} gap={2}>
                <Selector
                  label="Discovery Source"
                  options={SOURCE_OPTIONS}
                  value={source}
                  onChange={(v) => setSource((v as "auto" | "search" | "browser_use") || "auto")}
                />
                <NumberInput
                  label="Max Candidates"
                  min={1}
                  max={25}
                  isIntegerOnly
                  hasNumberSteppers
                  value={funnelLimit}
                  onChange={setFunnelLimit}
                />
              </Grid>
            </FormLayout>
            <HStack justify="end" gap={2} wrap="wrap">
              <Button
                variant="secondary"
                size="sm"
                icon={<Icon icon={Zap} size="xsm" />}
                label="Open Funnel Pipeline"
                onClick={() => onDiscoveryComplete()}
              />
              <Button
                variant="primary"
                size="sm"
                isLoading={runningFunnel}
                icon={<Icon icon={Play} size="xsm" />}
                label="Discover Funnel Candidates"
                onClick={() => void handleRunFunnelDiscover()}
              />
            </HStack>
          </VStack>
        </Card>

        {/* Prospect / Broken Link / Brand Mention Runner */}
        <Card padding={5} elevation="low">
          <VStack gap={3}>
            <HStack justify="between" align="center">
              <HStack gap={2} align="center">
                <Icon icon={Search} size="sm" />
                <Heading level={3}>Broken-Link &amp; Mention Discovery</Heading>
              </HStack>
              <Link onClick={() => onNavigate("domains")}>
                <HStack gap={1} align="center">
                  <Text type="label">View Domains</Text>
                  <Icon icon={ArrowRight} size="xsm" />
                </HStack>
              </Link>
            </HStack>
            <Divider />
            <FormLayout>
              <Selector
                label="Discovery Mode"
                options={MODE_OPTIONS}
                value={mode}
                onChange={(v) => setMode(v || "broken_link")}
              />
              <TextInput
                label="Query / Domain / Competitor Target"
                value={modeTarget}
                onChange={setModeTarget}
                placeholder='e.g. intitle:"resources" "unit conversion" site:.edu'
              />
              <NumberInput
                label="Max Pages to Inspect"
                min={1}
                max={25}
                isIntegerOnly
                hasNumberSteppers
                value={modeLimit}
                onChange={setModeLimit}
              />
            </FormLayout>
            <HStack justify="end">
              <Button
                variant="primary"
                size="sm"
                isLoading={runningMode}
                icon={<Icon icon={Play} size="xsm" />}
                label="Run Mode Discovery"
                onClick={() => void handleRunMode()}
              />
            </HStack>
          </VStack>
        </Card>
      </Grid>

      {/* Saved Queries Quick Run (Config CRUD is in Settings Tile 5) */}
      <Card padding={5} elevation="low">
        <VStack gap={3}>
          <HStack justify="between" align="center" gap={2} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={3}>Saved Discovery Queries ({queries.length})</Heading>
              <Text type="supporting" color="secondary">
                Launch queued discovery queries manually or edit the query list inside Settings
              </Text>
            </VStack>
            <HStack gap={2} align="center">
              <Button
                variant="ghost"
                size="sm"
                icon={<Icon icon={RefreshCw} size="xsm" />}
                label="Refresh"
                onClick={() => void load()}
              />
              <Button
                variant="secondary"
                size="sm"
                endContent={<Icon icon={ArrowRight} size="xsm" />}
                label="Edit Queries in Settings"
                onClick={() => onNavigate("settings?tile=discovery")}
              />
            </HStack>
          </HStack>
          <Divider />
          {queries.length === 0 ? (
            <EmptyState
              title="No Saved Discovery Queries"
              description="Add recurring queries in Settings under Discovery & Queries."
              isCompact
              actions={
                <Button
                  variant="primary"
                  size="sm"
                  label="Configure Queries in Settings"
                  onClick={() => onNavigate("settings?tile=discovery")}
                />
              }
            />
          ) : (
            <VStack gap={2}>
              {queries.map((q) => (
                <Section key={q.id} variant="muted" padding={3}>
                  <HStack justify="between" align="center" gap={3} wrap="wrap">
                    <VStack gap={0.5}>
                      <HStack gap={1.5} align="center" wrap="wrap">
                        <Badge variant="info" label={q.category} />
                        <Text type="code">{q.query_text}</Text>
                      </HStack>
                      <Text type="supporting" color="secondary" hasTabularNumbers>
                        {q.total_runs} runs, {q.prospects_found} sites found, last run{" "}
                        {formatTime(q.last_run_at)}
                      </Text>
                    </VStack>
                    <Button
                      variant="primary"
                      size="sm"
                      isLoading={runningQueryId === q.id}
                      icon={<Icon icon={Play} size="xsm" />}
                      label="Run Query"
                      onClick={() => void handleRunSavedQuery(q.id)}
                    />
                  </HStack>
                </Section>
              ))}
            </VStack>
          )}
        </VStack>
      </Card>
    </VStack>
  );
}

export function BacklinkStudioView({
  initialSubtab = "pipeline",
  onClearInitialSubtab,
  backlinkIntent,
  onClearBacklinkIntent,
  liveBrowserIntent,
  onClearLiveBrowserIntent,
  pendingQueueCount = 0,
  draftsPendingCount = 0,
  onNavigate,
  onNotify,
}: {
  initialSubtab?: BacklinkStudioSubtab;
  onClearInitialSubtab?: () => void;
  backlinkIntent?: { preset?: string; openDiscoverFunnel?: string; openBrandKit?: boolean } | null;
  onClearBacklinkIntent?: () => void;
  liveBrowserIntent?: LiveBrowserIntent | null;
  onClearLiveBrowserIntent?: () => void;
  pendingQueueCount?: number;
  draftsPendingCount?: number;
  onNavigate: (tab: string) => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [subtab, setSubtab] = useState<BacklinkStudioSubtab>(initialSubtab);
  const [browserIntent, setBrowserIntent] = useState<LiveBrowserIntent | null>(
    liveBrowserIntent ?? null
  );

  useEffect(() => {
    if (initialSubtab) {
      setSubtab(initialSubtab);
      onClearInitialSubtab?.();
    }
  }, [initialSubtab, onClearInitialSubtab]);

  useEffect(() => {
    if (liveBrowserIntent) {
      setBrowserIntent(liveBrowserIntent);
      setSubtab("live_browser");
      onClearLiveBrowserIntent?.();
    }
  }, [liveBrowserIntent, onClearLiveBrowserIntent]);

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        <LayoutHeader hasDivider>
          <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={1}>Link Building</Heading>
              <Text type="supporting" color="secondary">
                Find directories and websites, review submissions, complete tasks needing your help,
                and send outreach emails
              </Text>
            </VStack>
            <HStack gap={3} align="center">
              <Link onClick={() => onNavigate("settings?tile=browser")}>
                Browser &amp; Proxy Settings
              </Link>
              <Link onClick={() => onNavigate("settings?tile=brand-kit")}>
                Brand Kit
              </Link>
            </HStack>
          </HStack>
        </LayoutHeader>
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={4}>
            <TabList
              value={subtab}
              onChange={(val) => setSubtab(val as BacklinkStudioSubtab)}
              hasDivider
            >
              <Tab
                value="pipeline"
                label="Submissions & Channels"
                endContent={
                  pendingQueueCount > 0 ? (
                    <Badge variant="warning" label={String(pendingQueueCount)} />
                  ) : undefined
                }
              />
              <Tab value="live_browser" label="Guided Live Browser" />
              <Tab
                value="drafts"
                label="Outreach Emails"
                endContent={
                  draftsPendingCount > 0 ? (
                    <Badge variant="warning" label={String(draftsPendingCount)} />
                  ) : undefined
                }
              />
              <Tab value="discovery" label="Find New Sites" />
            </TabList>

            {subtab === "pipeline" && (
              <BacklinkFunnelsView
                embedded
                onNotify={onNotify}
                onNavigate={onNavigate}
                initialIntent={backlinkIntent}
                onClearInitialIntent={onClearBacklinkIntent}
                onOpenLiveBrowser={(url, actionId, opts) => {
                  setBrowserIntent({
                    url,
                    actionId,
                    autoTakeControl: opts?.mode !== "load_human_queue",
                    mode: opts?.mode,
                    includeFailed: opts?.includeFailed,
                  });
                  setSubtab("live_browser");
                }}
              />
            )}

            {subtab === "live_browser" && (
              <LiveBrowserView
                embedded
                onNotify={onNotify}
                onNavigate={onNavigate}
                initialIntent={browserIntent}
                onClearInitialIntent={() => setBrowserIntent(null)}
              />
            )}

            {subtab === "drafts" && <DraftsView embedded onNotify={onNotify} />}

            {subtab === "discovery" && (
              <DiscoveryRunnerPanel
                onNotify={onNotify}
                onNavigate={onNavigate}
                onDiscoveryComplete={() => setSubtab("pipeline")}
              />
            )}
          </VStack>
        </LayoutContent>
      }
    />
  );
}
