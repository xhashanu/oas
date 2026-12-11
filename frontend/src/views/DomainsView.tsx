import { useCallback, useEffect, useMemo, useState } from "react";
import { ColumnDef } from "@tanstack/react-table";
import { Ban, Plus, RefreshCw, RotateCcw, Search, ShieldCheck } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import { api, ListDomainsResponse, TargetDomainItem } from "../api/client";
import { DataTable } from "../components/DataTable";
import { DataTableViewOptions } from "../components/DataTableViewOptions";
import {
  formatAuthStateLabel,
  formatTime,
  LoadingState,
  normalizeExternalHttpUrl,
  StatusBadge,
} from "../components/ui";
import { useViewOptions } from "../hooks/useViewOptions";
import { DomainWorkspaceView, type OpenDomainTab } from "./DomainWorkspaceView";

const STATUS_OPTIONS = [
  { value: "all", label: "All Statuses" },
  { value: "discovered", label: "Discovered" },
  { value: "active", label: "Active" },
  { value: "engaged", label: "Engaged" },
  { value: "won", label: "Link Won" },
  { value: "suppressed", label: "Suppressed" },
];

const SITE_TYPE_FILTER_OPTIONS = [
  { value: "all", label: "All Types" },
  { value: "directory", label: "Directory" },
  { value: "edu", label: "University / .edu" },
  { value: "blog", label: "Tech Blog" },
  { value: "github", label: "GitHub Org" },
  { value: "media", label: "Media / PR" },
  { value: "saas", label: "SaaS" },
  { value: "website", label: "Website" },
];

const AUTH_STATE_OPTIONS = [
  { value: "all", label: "All Site Access" },
  { value: "logged_in", label: "Logged-In" },
  { value: "public_supported", label: "Public Supported" },
  { value: "login_required", label: "Needs Login" },
  { value: "unclassified", label: "Unclassified" },
  { value: "blocked", label: "Blocked / Omitted" },
];

const OMIT_REASON_OPTIONS = [
  { value: "ip_blocked", label: "IP Blocked (site blocks our IP / WAF)" },
  { value: "discarded", label: "Discarded (funny / irrelevant / spam)" },
  { value: "broken_site", label: "Broken Site (dead / invalid forms)" },
];

const DOMAIN_PRESETS = [
  { id: "logged_in", label: "Logged-In & Auto-Ready" },
  { id: "needs_login", label: "Needs Login / Queue" },
  { id: "blocked", label: "Omitted / IP Blocked" },
  { id: "has_live_links", label: "Has Live Links" },
  { id: "needs_action", label: "Needs Action" },
  { id: "has_saved_profile", label: "Has Saved Profile" },
  { id: "email_ready", label: "Email Ready" },
];

const DOMAIN_COLUMNS_META = [
  { id: "domain", label: "Domain" },
  { id: "auth_state", label: "Site Access" },
  { id: "site_type", label: "Type" },
  { id: "status", label: "Status" },
  { id: "links_live_count", label: "Live Links" },
  { id: "funnels", label: "Funnels & Opps" },
  { id: "best_contact", label: "Best Contact" },
  { id: "profiles", label: "Saved Profiles" },
  { id: "last_activity_at", label: "Last Activity" },
  { id: "actions", label: "Actions" },
];

export function DomainsView({
  onNotify,
  onNavigate,
  activeDomainId,
  focusProspectId,
  openDomainTabs = [],
  onOpenDomain,
  onSelectDomainTab,
  onCloseDomainTab,
  onBackToDomains,
  onSyncDomainTabMeta,
  onOpenSeoAudit,
  onOpenLiveBrowser,
  onOpenMailboxCompose,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  activeDomainId?: number | null;
  focusProspectId?: number | null;
  openDomainTabs?: OpenDomainTab[];
  onOpenDomain: (item: OpenDomainTab) => void;
  onSelectDomainTab: (domainId: number) => void;
  onCloseDomainTab: (domainId: number) => void;
  onBackToDomains: () => void;
  onSyncDomainTabMeta?: (tab: OpenDomainTab) => void;
  onOpenSeoAudit?: (url: string) => void;
  onOpenLiveBrowser: (url?: string, actionId?: number) => void;
  onOpenMailboxCompose?: (email: string) => void;
}) {
  const [data, setData] = useState<ListDomainsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [statusFilter, setStatusFilter] = useState("all");
  const [siteTypeFilter, setSiteTypeFilter] = useState("all");
  const [authStateFilter, setAuthStateFilter] = useState("all");
  const [showBlocked, setShowBlocked] = useState(false);
  const [search, setSearch] = useState("");
  const [batchVerifying, setBatchVerifying] = useState(false);
  const [restoringId, setRestoringId] = useState<number | null>(null);

  // Omit domain confirmation dialog
  const [omitTarget, setOmitTarget] = useState<TargetDomainItem | null>(null);
  const [omitReason, setOmitReason] = useState("ip_blocked");
  const [omitNotes, setOmitNotes] = useState("");
  const [omitting, setOmitting] = useState(false);

  // Create Domain dialog
  const [showCreate, setShowCreate] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newDomain, setNewDomain] = useState("");
  const [newDisplayName, setNewDisplayName] = useState("");
  const [newSiteType, setNewSiteType] = useState("website");
  const [newPriority, setNewPriority] = useState(50);
  const [newNotes, setNewNotes] = useState("");

  const viewOpts = useViewOptions("oas.view.domains", {
    density: "compact",
    layout: "table",
  });

  const activePreset = viewOpts.options.activePreset;
  const includeBlocked =
    showBlocked ||
    authStateFilter === "blocked" ||
    statusFilter === "suppressed" ||
    activePreset === "blocked";

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.listDomains({
        status: statusFilter !== "all" ? statusFilter : undefined,
        site_type: siteTypeFilter !== "all" ? siteTypeFilter : undefined,
        auth_state: authStateFilter !== "all" ? authStateFilter : undefined,
        include_blocked: includeBlocked,
        preset: activePreset && activePreset !== "all" ? activePreset : undefined,
        search: search.trim() || undefined,
        limit: 100,
      });
      setData(res);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load domains", "error");
    } finally {
      setLoading(false);
    }
  }, [statusFilter, siteTypeFilter, authStateFilter, includeBlocked, activePreset, search, onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleBatchVerify = async () => {
    setBatchVerifying(true);
    try {
      const res = await api.verifyProspectsBatch({ limit: 25 });
      onNotify(
        `Verified ${res.summary.verified} | Risky ${res.summary.risky} | Invalid ${res.summary.invalid}`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Batch verification failed", "error");
    } finally {
      setBatchVerifying(false);
    }
  };

  const handleCreateDomain = async () => {
    if (!newDomain.trim()) {
      onNotify("Domain is required", "error");
      return;
    }
    setCreating(true);
    try {
      const created = await api.createDomain({
        domain: newDomain.trim(),
        display_name: newDisplayName.trim() || undefined,
        site_type: newSiteType,
        priority_score: newPriority,
        notes: newNotes.trim() || undefined,
      });
      onNotify(`Added domain ${created.domain}`);
      setNewDomain("");
      setNewDisplayName("");
      setNewNotes("");
      setShowCreate(false);
      await load();
      onOpenDomain({
        id: created.id,
        domain: created.domain,
        auth_state: created.auth_state,
      });
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to create domain", "error");
    } finally {
      setCreating(false);
    }
  };

  const handleOmitConfirm = async () => {
    if (!omitTarget) return;
    setOmitting(true);
    try {
      const res = await api.omitDomain(omitTarget.id, {
        reason: omitReason,
        notes: omitNotes.trim() || undefined,
      });
      onNotify(
        `Omitted ${res.domain.domain} (${res.rejected_actions} actions, ${res.cancelled_drafts} drafts cancelled, ${res.closed_tabs.length} tab(s) closed)`
      );
      setOmitTarget(null);
      setOmitNotes("");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to omit domain", "error");
    } finally {
      setOmitting(false);
    }
  };

  const handleRestoreDomain = useCallback(
    async (item: TargetDomainItem) => {
      setRestoringId(item.id);
      try {
        await api.restoreDomain(item.id);
        onNotify(`Restored ${item.domain} to Unclassified (requires review)`);
        await load();
      } catch (err) {
        onNotify(err instanceof Error ? err.message : "Failed to restore domain", "error");
      } finally {
        setRestoringId(null);
      }
    },
    [load, onNotify]
  );

  const columns = useMemo<ColumnDef<TargetDomainItem, unknown>[]>(
    () => [
      {
        id: "domain",
        accessorKey: "domain",
        header: "Target Website",
        cell: ({ row }) => {
          const item = row.original;
          const externalUrl = normalizeExternalHttpUrl(`https://${item.domain}`);
          return (
            <VStack gap={0.5}>
              <HStack gap={1.5} align="center" wrap="wrap">
                <Text type="label">{item.domain}</Text>
                {(item.needs_attention_count ?? 0) > 0 && (
                  <Badge variant="warning" label={`${item.needs_attention_count} attention`} />
                )}
                {externalUrl && (
                  <Link href={externalUrl} isExternalLink target="_blank" rel="noopener noreferrer">
                    Open ↗
                  </Link>
                )}
              </HStack>
              {item.display_name && item.display_name !== item.domain && (
                <Text type="supporting" color="secondary">
                  {item.display_name}
                </Text>
              )}
            </VStack>
          );
        },
      },
      {
        id: "auth_state",
        accessorKey: "auth_state",
        header: "Site Access",
        cell: ({ row }) => {
          const item = row.original;
          const authState = item.auth_state || "unclassified";
          return (
            <VStack gap={0.5}>
              <HStack gap={1} align="center" wrap="wrap">
                <StatusBadge status={authState} />
                {item.auto_run_supported && <Badge variant="success" label="Auto" />}
              </HStack>
              {item.blocked_reason ? (
                <Text type="supporting" color="secondary">
                  {item.blocked_reason}
                </Text>
              ) : (
                <Text type="supporting" color="secondary">
                  {formatAuthStateLabel(authState)}
                </Text>
              )}
            </VStack>
          );
        },
      },
      {
        id: "site_type",
        accessorKey: "site_type",
        header: "Type",
        cell: ({ row }) => <Badge variant="neutral" label={row.original.site_type} />,
      },
      {
        id: "status",
        accessorKey: "status",
        header: "Status",
        cell: ({ row }) => (
          <HStack gap={1.5} align="center">
            <StatusBadge status={row.original.status} />
            <Badge variant="info" label={`P${row.original.priority_score}`} />
          </HStack>
        ),
      },
      {
        id: "links_live_count",
        accessorKey: "links_live_count",
        header: "Live Links",
        cell: ({ row }) => {
          const item = row.original;
          return (
            <HStack gap={1.5} align="center">
              <Badge
                variant={item.links_live_count > 0 ? "success" : "neutral"}
                label={String(item.links_live_count)}
              />
              {item.dofollow_count > 0 && (
                <Text type="supporting" color="secondary">
                  ({item.dofollow_count} dofollow)
                </Text>
              )}
            </HStack>
          );
        },
      },
      {
        id: "funnels",
        header: "Funnels & Opps",
        cell: ({ row }) => {
          const item = row.original;
          const funnels = item.active_funnels ?? [];
          return (
            <VStack gap={0.5}>
              <Text type="supporting">
                {item.actions_count ?? 0} funnel · {item.prospects_count ?? 0} email
              </Text>
              {funnels.length > 0 && (
                <HStack gap={1} wrap="wrap">
                  {funnels.slice(0, 2).map((f) => (
                    <Badge key={f} variant="info" label={f} />
                  ))}
                </HStack>
              )}
            </VStack>
          );
        },
      },
      {
        id: "best_contact",
        header: "Best Contact",
        cell: ({ row }) => {
          const item = row.original;
          const score = item.best_deliverability_score ?? 0;
          if (!item.best_verification_status && score === 0) {
            return (
              <Text type="supporting" color="secondary">
                No email yet
              </Text>
            );
          }
          return (
            <VStack gap={0.5}>
              <StatusBadge status={item.best_verification_status || "unverified"} />
              <ProgressBar
                label="Deliverability"
                isLabelHidden
                value={score}
                max={100}
                variant={score >= 70 ? "success" : score >= 45 ? "warning" : "accent"}
              />
            </VStack>
          );
        },
      },
      {
        id: "profiles",
        header: "Profiles & Session",
        cell: ({ row }) => {
          const item = row.original;
          const count = item.saved_profiles_count ?? item.credentials_count ?? 0;
          return (
            <HStack gap={1.5} align="center">
              <Badge variant={count > 0 ? "info" : "neutral"} label={`${count} saved`} />
              {item.has_session && <Badge variant="success" label="Cookies" />}
            </HStack>
          );
        },
      },
      {
        id: "last_activity_at",
        accessorKey: "last_activity_at",
        header: "Last Activity",
        cell: ({ row }) => (
          <Text type="supporting" color="secondary">
            {formatTime(row.original.last_activity_at)}
          </Text>
        ),
      },
      {
        id: "actions",
        header: "Actions",
        cell: ({ row }) => {
          const item = row.original;
          const isBlocked = item.auth_state === "blocked" || item.status === "suppressed";
          return (
            <HStack gap={1.5} align="center">
              <Button
                variant="secondary"
                size="sm"
                label="Open"
                onClick={() =>
                  onOpenDomain({
                    id: item.id,
                    domain: item.domain,
                    auth_state: item.auth_state,
                  })
                }
              />
              {isBlocked ? (
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<Icon icon={RotateCcw} size="xsm" />}
                  label="Restore"
                  isLoading={restoringId === item.id}
                  onClick={() => void handleRestoreDomain(item)}
                />
              ) : (
                <Button
                  variant="ghost"
                  size="sm"
                  icon={<Icon icon={Ban} size="xsm" />}
                  label="Omit"
                  onClick={() => {
                    setOmitTarget(item);
                    setOmitReason("ip_blocked");
                    setOmitNotes("");
                  }}
                />
              )}
            </HStack>
          );
        },
      },
    ],
    [onOpenDomain, restoringId, handleRestoreDomain]
  );

  const summary = data?.summary;
  const rows = data?.domains ?? [];
  const loggedInCount =
    (summary?.by_auth_state?.logged_in ?? 0) +
    (summary?.by_auth_state?.public_supported ?? 0);
  const needsLoginCount =
    (summary?.by_auth_state?.login_required ?? 0) +
    (summary?.by_auth_state?.unclassified ?? 0);
  const blockedCount = summary?.by_auth_state?.blocked ?? 0;

  if (activeDomainId != null) {
    return (
      <DomainWorkspaceView
        domainId={activeDomainId}
        focusProspectId={focusProspectId}
        openTabs={openDomainTabs}
        onSelectTabDomain={onSelectDomainTab}
        onCloseTabDomain={onCloseDomainTab}
        onBackToDirectory={onBackToDomains}
        onDomainUpdated={() => void load()}
        onDomainSyncTabMeta={(tabMeta) => onSyncDomainTabMeta?.(tabMeta)}
        onNavigate={onNavigate}
        onOpenSeoAudit={onOpenSeoAudit}
        onOpenLiveBrowser={onOpenLiveBrowser}
        onOpenMailboxCompose={onOpenMailboxCompose}
        onNotify={onNotify}
      />
    );
  }

  return (
    <>
      <Layout
        height="auto"
        padding={0}
        header={
        <LayoutHeader hasDivider>
          <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={1}>Domains</Heading>
              <Text type="supporting" color="secondary">
                1 canonical row per target website across email outreach, 10 backlink funnels, and saved logins
              </Text>
            </VStack>
            <HStack gap={2} align="center" wrap="wrap">
              <Button
                variant="secondary"
                size="sm"
                isLoading={batchVerifying}
                icon={<Icon icon={ShieldCheck} size="xsm" />}
                label="Verify Pending Emails"
                onClick={() => void handleBatchVerify()}
              />
              <Button
                variant="primary"
                size="sm"
                icon={<Icon icon={Plus} size="xsm" />}
                label="Add Domain"
                onClick={() => setShowCreate(true)}
              />
            </HStack>
          </HStack>
        </LayoutHeader>
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={4}>
            {/* Domain Summary Strip */}
            <Grid columns={{ minWidth: 190, max: 4 }} gap={3}>
              <Card padding={4} elevation="low">
                <VStack gap={0.5}>
                  <Text type="supporting" color="secondary">
                    Canonical Domains
                  </Text>
                  <Text type="display-2" weight="bold" hasTabularNumbers>
                    {summary?.total_domains ?? 0}
                  </Text>
                  <Text type="supporting" color="secondary">
                    Live links on {summary?.domains_with_live_links ?? 0} domains
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={0.5}>
                  <Text type="supporting" color="secondary">
                    Logged-In & Auto-Ready
                  </Text>
                  <Text type="display-2" weight="bold" color="primary" hasTabularNumbers>
                    {loggedInCount}
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={0.5}>
                  <Text type="supporting" color="secondary">
                    Needs Login / Queue
                  </Text>
                  <Text type="display-2" weight="bold" hasTabularNumbers>
                    {needsLoginCount}
                  </Text>
                </VStack>
              </Card>
              <Card padding={4} elevation="low">
                <VStack gap={0.5}>
                  <Text type="supporting" color="secondary">
                    Omitted / IP Blocked
                  </Text>
                  <HStack justify="between" align="center">
                    <Text type="display-2" weight="bold" hasTabularNumbers>
                      {blockedCount}
                    </Text>
                    <Link onClick={() => onNavigate("settings?tile=deliverability")}>
                      Rules →
                    </Link>
                  </HStack>
                </VStack>
              </Card>
            </Grid>

            {openDomainTabs.length > 0 && (
              <Card padding={3} elevation="low">
                <HStack gap={2} align="center" wrap="wrap">
                  <Text type="supporting" color="secondary" weight="semibold">
                    Open Workspace Tabs:
                  </Text>
                  {openDomainTabs.map((t) => (
                    <Button
                      key={t.id}
                      variant="secondary"
                      size="sm"
                      label={t.domain}
                      onClick={() => onSelectDomainTab(t.id)}
                    />
                  ))}
                </HStack>
              </Card>
            )}

            {/* Filter & View Bar */}
            <Card padding={4} elevation="low">
              <VStack gap={3}>
                <HStack gap={2} align="end" wrap="wrap">
                  <TextInput
                    label="Search Domains"
                    size="sm"
                    value={search}
                    onChange={setSearch}
                    placeholder="domain.com or name..."
                    startIcon={<Icon icon={Search} size="xsm" />}
                    hasClear
                  />
                  <Selector
                    label="Site Access"
                    size="sm"
                    options={AUTH_STATE_OPTIONS}
                    value={authStateFilter}
                    onChange={(v) => setAuthStateFilter(v || "all")}
                  />
                  <Selector
                    label="Status"
                    size="sm"
                    options={STATUS_OPTIONS}
                    value={statusFilter}
                    onChange={(v) => setStatusFilter(v || "all")}
                  />
                  <Selector
                    label="Site Type"
                    size="sm"
                    options={SITE_TYPE_FILTER_OPTIONS}
                    value={siteTypeFilter}
                    onChange={(v) => setSiteTypeFilter(v || "all")}
                  />
                  <CheckboxInput
                    label="Include Omitted / Blocked"
                    size="sm"
                    value={showBlocked}
                    onChange={setShowBlocked}
                  />
                  <Button
                    variant="secondary"
                    size="sm"
                    icon={<Icon icon={RefreshCw} size="xsm" />}
                    label="Refresh"
                    onClick={() => void load()}
                  />
                </HStack>

                <DataTableViewOptions
                  density={viewOpts.options.density}
                  onDensityChange={viewOpts.setDensity}
                  layout={viewOpts.options.layout}
                  onLayoutChange={viewOpts.setLayout}
                  columns={DOMAIN_COLUMNS_META}
                  columnVisibility={viewOpts.options.columnVisibility}
                  onToggleColumn={viewOpts.toggleColumn}
                  presets={DOMAIN_PRESETS}
                  activePreset={viewOpts.options.activePreset}
                  onSelectPreset={viewOpts.setActivePreset}
                  onReset={viewOpts.resetOptions}
                />
              </VStack>
            </Card>

            {/* Domain Table */}
            {loading && !data ? (
              <LoadingState text="Loading canonical target domains..." />
            ) : rows.length === 0 ? (
              <EmptyState
                title="No Target Domains Found"
                description="Run Discovery in Backlink Studio or click Add Domain above to track your first website."
                actions={
                  <Button
                    variant="primary"
                    size="sm"
                    label="Open Discovery Runner"
                    onClick={() => onNavigate("backlinks?subtab=discovery")}
                  />
                }
              />
            ) : (
              <DataTable
                data={rows}
                columns={columns}
                density={viewOpts.tableDensity}
                columnVisibility={viewOpts.options.columnVisibility}
                onColumnVisibilityChange={viewOpts.setColumnVisibility}
                emptyMessage="No matching domains found."
                onRowClick={(item) =>
                  onOpenDomain({
                    id: item.id,
                    domain: item.domain,
                    auth_state: item.auth_state,
                  })
                }
              />
            )}
          </VStack>
        </LayoutContent>
      }
    />

      {/* Add Domain Modal */}
      <Dialog isOpen={showCreate} onOpenChange={setShowCreate}>
        <Layout
          height="auto"
          padding={0}
          header={
            <DialogHeader
              title="Add Target Domain"
              onOpenChange={setShowCreate}
              hasDivider
            />
          }
          content={
            <LayoutContent padding={4}>
              <VStack gap={3}>
                <FormLayout>
                  <Grid columns={2} gap={3}>
                    <TextInput
                      label="Canonical Domain or URL"
                      value={newDomain}
                      onChange={setNewDomain}
                      placeholder="futurepedia.io"
                      isRequired
                    />
                    <TextInput
                      label="Display Name (optional)"
                      value={newDisplayName}
                      onChange={setNewDisplayName}
                      placeholder="Futurepedia AI Directory"
                    />
                    <Selector
                      label="Site Classification"
                      options={SITE_TYPE_FILTER_OPTIONS.filter((o) => o.value !== "all")}
                      value={newSiteType}
                      onChange={(v) => setNewSiteType(v || "website")}
                    />
                    <NumberInput
                      label="Priority Score"
                      min={0}
                      max={100}
                      isIntegerOnly
                      hasNumberSteppers
                      value={newPriority}
                      onChange={setNewPriority}
                    />
                  </Grid>
                </FormLayout>
                <TextArea
                  label="Notes (optional)"
                  value={newNotes}
                  onChange={setNewNotes}
                  rows={2}
                />
              </VStack>
            </LayoutContent>
          }
          footer={
            <LayoutFooter hasDivider>
              <HStack justify="end" gap={2} width="100%">
                <Button variant="secondary" size="sm" label="Cancel" onClick={() => setShowCreate(false)} />
                <Button
                  variant="primary"
                  size="sm"
                  isLoading={creating}
                  label="Create Domain"
                  onClick={() => void handleCreateDomain()}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      {/* Omit & Discard Domain Dialog */}
      <Dialog
        isOpen={Boolean(omitTarget)}
        onOpenChange={(open) => {
          if (!open) setOmitTarget(null);
        }}
      >
        <Layout
          height="auto"
          padding={0}
          header={
            <DialogHeader
              title={`Omit & Discard ${omitTarget?.domain ?? ""}`}
              onOpenChange={(open) => {
                if (!open) setOmitTarget(null);
              }}
              hasDivider
            />
          }
          content={
            <LayoutContent padding={4}>
              <VStack gap={3}>
                <Text type="body">
                  Suppressed sites are excluded from discovery, outreach, browser previews, and
                  bot auto-runs. Pending drafts, actions, queued jobs, and open browser tabs
                  for this domain will be cancelled and closed immediately.
                </Text>
                <Selector
                  label="Reason"
                  options={OMIT_REASON_OPTIONS}
                  value={omitReason}
                  onChange={(v) => setOmitReason(v || "ip_blocked")}
                />
                <TextArea
                  label="Notes (optional)"
                  value={omitNotes}
                  onChange={setOmitNotes}
                  placeholder="e.g. Cloudflare WAF 403 from server IP, or broken/spammy directory"
                  rows={2}
                />
              </VStack>
            </LayoutContent>
          }
          footer={
            <LayoutFooter hasDivider>
              <HStack justify="end" gap={2} width="100%">
                <Button
                  variant="secondary"
                  size="sm"
                  label="Cancel"
                  onClick={() => setOmitTarget(null)}
                />
                <Button
                  variant="destructive"
                  size="sm"
                  isLoading={omitting}
                  label="Omit & Discard Site"
                  onClick={() => void handleOmitConfirm()}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>
    </>
  );
}
