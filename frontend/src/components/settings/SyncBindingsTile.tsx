import { useCallback, useEffect, useState } from "react";
import { Calendar, FileSpreadsheet, Plus, RefreshCw, Search, Trash2 } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Link } from "@astryxdesign/core/Link";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  AnalyticsSourcesResponse,
  AnalyticsSummaryResponse,
  api,
  SyncStatusResponse,
  WorkspaceSyncDiscoverResponse,
  WorkspaceSyncStatusResponse,
} from "../../api/client";
import { formatTime, LoadingState } from "../ui";

export function SyncBindingsTile({
  overviewComponents,
  onNotify,
  onNavigate,
}: {
  overviewComponents?: Record<string, unknown>;
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate?: (tab: string) => void;
}) {
  const [loading, setLoading] = useState(true);
  const [syncStateRes, setSyncStateRes] = useState<SyncStatusResponse | null>(null);
  const [sources, setSources] = useState<AnalyticsSourcesResponse | null>(null);
  const [analyticsSummary, setAnalyticsSummary] = useState<AnalyticsSummaryResponse | null>(null);
  const [opsStatus, setOpsStatus] = useState<WorkspaceSyncStatusResponse | null>(null);
  const [opsDiscovered, setOpsDiscovered] = useState<WorkspaceSyncDiscoverResponse | null>(null);

  // Analytics binding form state
  const [acctId, setAcctId] = useState<number>(0);
  const [ga4Input, setGa4Input] = useState("");
  const [gscInput, setGscInput] = useState("");
  const [propKey, setPropKey] = useState("default");
  const [isPrimary, setIsPrimary] = useState(true);

  // Calendar / Sheet binding state
  const [opsBindingType, setOpsBindingType] = useState<"calendar_goals" | "sheet_master">(
    "calendar_goals"
  );
  const [opsExternalId, setOpsExternalId] = useState("");
  const [opsPropKey, setOpsPropKey] = useState("default");
  const [opsIsPrimary, setOpsIsPrimary] = useState(true);
  const [newCalName, setNewCalName] = useState("Toolbox24 Growth OS Goals");
  const [newSheetName, setNewSheetName] = useState("Toolbox24 Growth OS Master");
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [sysRes, srcRes, sumRes, opsRes] = await Promise.allSettled([
        api.getSyncStatus(),
        api.getAnalyticsSources(),
        api.getAnalyticsSummary({ days: 7 }),
        api.getWorkspaceSyncStatus(),
      ]);
      if (sysRes.status === "fulfilled") setSyncStateRes(sysRes.value);
      if (srcRes.status === "fulfilled") {
        setSources(srcRes.value);
        if (!acctId && srcRes.value.ops_accounts.length > 0) {
          setAcctId(srcRes.value.bound_account_id || srcRes.value.ops_accounts[0].id);
        }
        if (!ga4Input && srcRes.value.ga4_property_id) setGa4Input(srcRes.value.ga4_property_id);
        if (!gscInput && srcRes.value.gsc_site_url) setGscInput(srcRes.value.gsc_site_url);
      }
      if (sumRes.status === "fulfilled") setAnalyticsSummary(sumRes.value);
      if (opsRes.status === "fulfilled") setOpsStatus(opsRes.value);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const handleDiscoverAnalytics = async () => {
    if (!acctId) return;
    setBusy("discover_analytics");
    try {
      const res = await api.getAnalyticsSources({ account_id: acctId, discover: true, refresh: true });
      setSources(res);
      onNotify(
        `Discovered ${res.ga4_properties.length} GA4 property(ies) & ${res.gsc_sites.length} GSC site(s)`
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Analytics discovery failed", "error");
    } finally {
      setBusy(null);
    }
  };

  const handleSaveAnalyticsBinding = async () => {
    if (!acctId || (!ga4Input.trim() && !gscInput.trim())) return;
    setBusy("save_analytics");
    try {
      await api.saveAnalyticsSources({
        workspace_account_id: acctId,
        ga4_property_id: ga4Input.trim() || null,
        gsc_site_url: gscInput.trim() || null,
        property_key: propKey.trim() || "default",
        is_primary: isPrimary,
      });
      onNotify("Saved GA4 / GSC property binding");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save binding", "error");
    } finally {
      setBusy(null);
    }
  };

  const handleDiscoverOps = async () => {
    if (!acctId) return;
    setBusy("discover_ops");
    try {
      const res = await api.discoverWorkspaceSyncResources(acctId);
      setOpsDiscovered(res);
      onNotify(`Found ${res.calendars.length} calendar(s) & ${res.spreadsheets.length} spreadsheet(s)`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Workspace resource discovery failed", "error");
    } finally {
      setBusy(null);
    }
  };

  const handleSaveOpsBinding = async () => {
    if (!acctId || !opsExternalId.trim()) return;
    setBusy("save_ops");
    try {
      await api.upsertWorkspaceSyncBinding({
        binding_type: opsBindingType,
        workspace_account_id: acctId,
        external_id: opsExternalId.trim(),
        property_key: opsPropKey.trim() || "default",
        is_primary: opsIsPrimary,
      });
      onNotify(`Saved ${opsBindingType} binding`);
      setOpsExternalId("");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save binding", "error");
    } finally {
      setBusy(null);
    }
  };

  const handleCreateCal = async () => {
    setBusy("create_cal");
    try {
      const res = await api.createWorkspaceCalendar({
        summary: newCalName.trim() || "Toolbox24 Growth OS Goals",
        account_id: acctId || undefined,
        bind: true,
      });
      onNotify(`Created & bound Google Calendar '${res.calendar.summary}'`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Calendar creation failed", "error");
    } finally {
      setBusy(null);
    }
  };

  const handleCreateSheet = async () => {
    setBusy("create_sheet");
    try {
      const res = await api.createWorkspaceSheet({
        title: newSheetName.trim() || "Toolbox24 Growth OS Master",
        account_id: acctId || undefined,
        bind: true,
        sync_immediately: true,
      });
      onNotify(`Created & bound 4-Tab Master Sheet '${res.spreadsheet.name}'`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Spreadsheet creation failed", "error");
    } finally {
      setBusy(null);
    }
  };

  const handleDeleteBinding = async (id: number) => {
    setBusy(`del_${id}`);
    try {
      await api.deleteWorkspaceSyncBinding(id);
      onNotify(`Deleted binding #${id}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Delete binding failed", "error");
    } finally {
      setBusy(null);
    }
  };

  const handleForceSync = async (kind: "snapshot" | "analytics" | "reconcile") => {
    setBusy(`force_${kind}`);
    try {
      if (kind === "snapshot") {
        await api.triggerSnapshot(true);
        onNotify("Forced daily metrics snapshot completed");
      } else if (kind === "analytics") {
        await api.syncAnalytics({ account_id: acctId || undefined, force: true, days_back: 14 });
        onNotify("Forced GA4/GSC live sync completed");
      } else {
        const res = await api.reconcileGoalsFromSheet({});
        onNotify(`Reconciled ${res.reconciled.length} goal(s) from Goals_Board`);
      }
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Sync operation failed", "error");
    } finally {
      setBusy(null);
    }
  };

  if (loading && !syncStateRes) {
    return <LoadingState text="Loading analytics & workspace sync bindings..." />;
  }

  const acctOptions =
    sources && sources.ops_accounts.length > 0
      ? sources.ops_accounts.map((a) => ({ value: String(a.id), label: `${a.label} (${a.account_role})` }))
      : [{ value: "0", label: "No active workspace_ops / both account" }];

  const ga4Options = (sources?.ga4_properties ?? []).map((p) => ({
    value: p.property_id,
    label: `${p.display_name} (${p.property_id})`,
  }));
  const gscOptions = (sources?.gsc_sites ?? []).map((s) => ({
    value: s.site_url,
    label: `${s.site_url} (${s.permission_level})`,
  }));

  const pagespeedComp =
    overviewComponents?.pagespeed_v5 && typeof overviewComponents.pagespeed_v5 === "object"
      ? (overviewComponents.pagespeed_v5 as Record<string, unknown>)
      : null;

  return (
    <VStack gap={5}>
      {/* SyncGuard & API Status Strip */}
      <Card padding={5} elevation="low">
        <VStack gap={3}>
          <HStack justify="between" align="center" wrap="wrap" gap={2}>
            <VStack gap={0.5}>
              <Heading level={3}>SyncGuard 24h Cooldown &amp; External SEO Quotas</Heading>
              <Text type="supporting" color="secondary">
                Content-hash &amp; cooldown cache avoiding redundant API calls across Analytics, Snapshots, GitHub &amp; Sheets
              </Text>
            </VStack>
            <HStack gap={2} wrap="wrap">
              <Badge
                variant="info"
                label={`${syncStateRes?.total_calls_saved ?? 0} Calls Saved`}
              />
              {analyticsSummary?.seo_intel && (
                <Badge
                  variant={analyticsSummary.seo_intel.configured ? "success" : "neutral"}
                  label={`Keyword Planner: ${
                    analyticsSummary.seo_intel.configured
                      ? `${analyticsSummary.seo_intel.used_today}/${analyticsSummary.seo_intel.daily_limit}`
                      : "Not Configured"
                  }`}
                />
              )}
              {pagespeedComp && (
                <Badge
                  variant="info"
                  label={`PageSpeed v5: ${String(pagespeedComp.used ?? 0)}/${String(
                    pagespeedComp.daily_limit ?? 100
                  )}`}
                />
              )}
            </HStack>
          </HStack>
          <Divider />
          <HStack gap={2} wrap="wrap">
            <Button
              variant="secondary"
              size="sm"
              isLoading={busy === "force_snapshot"}
              icon={<Icon icon={RefreshCw} size="xsm" />}
              label="Force Daily Snapshot"
              onClick={() => void handleForceSync("snapshot")}
            />
            <Button
              variant="secondary"
              size="sm"
              isLoading={busy === "force_analytics"}
              icon={<Icon icon={RefreshCw} size="xsm" />}
              label="Force GA4/GSC Live Sync"
              onClick={() => void handleForceSync("analytics")}
            />
            <Button
              variant="secondary"
              size="sm"
              isLoading={busy === "force_reconcile"}
              icon={<Icon icon={FileSpreadsheet} size="xsm" />}
              label="Reconcile Goals_Board from Sheet"
              onClick={() => void handleForceSync("reconcile")}
            />
          </HStack>
          {(syncStateRes?.states ?? []).length > 0 && (
            <VStack gap={1.5}>
              {syncStateRes!.states.map((st) => (
                <Section key={st.resource_key} variant="muted" padding={2}>
                  <HStack justify="between" align="center" gap={2} wrap="wrap">
                    <HStack gap={2} align="center">
                      <Text type="code">{st.resource_key}</Text>
                      <Badge variant={st.last_status === "ok" ? "success" : "neutral"} label={st.last_status || "idle"} />
                      <Badge variant="info" label={`${st.calls_saved_count} saved`} />
                    </HStack>
                    <Text type="supporting" color="secondary">
                      Last synced {formatTime(st.last_synced_at)}
                    </Text>
                  </HStack>
                </Section>
              ))}
            </VStack>
          )}
        </VStack>
      </Card>

      {/* GA4 & Search Console Multi-Property Bindings */}
      <Card padding={5} elevation="low">
        <VStack gap={4}>
          <HStack justify="between" align="center" gap={2} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={3}>GA4 &amp; Google Search Console Bindings</Heading>
              <Text type="supporting" color="secondary">
                Discover properties from your connected Workspace Ops account and save primary/multi-site bindings
              </Text>
            </VStack>
            <Button
              variant="secondary"
              size="sm"
              isLoading={busy === "discover_analytics"}
              isDisabled={!acctId}
              icon={<Icon icon={Search} size="xsm" />}
              label="Discover GA4 & GSC"
              onClick={() => void handleDiscoverAnalytics()}
            />
          </HStack>
          <Divider />

          {sources && sources.ops_accounts.length === 0 && (
            <Banner
              status="warning"
              title="No active Workspace Ops account"
              description="Connect a workspace_ops or both Google account in the Workspaces & OAuth tile first."
              endContent={
                onNavigate && (
                  <Button
                    variant="secondary"
                    size="sm"
                    label="Open Workspaces Tile"
                    onClick={() => onNavigate("settings?tile=workspaces")}
                  />
                )
              }
            />
          )}

          <FormLayout>
            <Grid columns={{ minWidth: 220, max: 3 }} gap={3}>
              <Selector
                label="Google Account"
                options={acctOptions}
                value={String(acctId)}
                onChange={(v) => setAcctId(Number(v))}
              />
              <TextInput
                label="GA4 Property ID"
                value={ga4Input}
                onChange={setGa4Input}
                placeholder="412345678"
              />
              <TextInput
                label="Search Console Site URL"
                value={gscInput}
                onChange={setGscInput}
                placeholder="sc-domain:toolbox24.org"
              />
            </Grid>

            {(ga4Options.length > 0 || gscOptions.length > 0) && (
              <Grid columns={{ minWidth: 240, max: 2 }} gap={3}>
                {ga4Options.length > 0 && (
                  <Selector
                    label="Pick Discovered GA4 Property"
                    options={ga4Options}
                    value={ga4Input}
                    onChange={(v) => setGa4Input(v || "")}
                  />
                )}
                {gscOptions.length > 0 && (
                  <Selector
                    label="Pick Discovered GSC Site"
                    options={gscOptions}
                    value={gscInput}
                    onChange={(v) => setGscInput(v || "")}
                  />
                )}
              </Grid>
            )}

            <HStack justify="between" align="end" gap={3} wrap="wrap">
              <HStack gap={3} align="end" wrap="wrap">
                <TextInput
                  label="Property Key"
                  size="sm"
                  value={propKey}
                  onChange={setPropKey}
                  placeholder="default"
                />
                <CheckboxInput
                  label="Primary Property"
                  value={isPrimary}
                  onChange={setIsPrimary}
                />
              </HStack>
              <Button
                variant="primary"
                size="sm"
                isLoading={busy === "save_analytics"}
                isDisabled={!acctId || (!ga4Input.trim() && !gscInput.trim())}
                label="Save GA4 / GSC Binding"
                onClick={() => void handleSaveAnalyticsBinding()}
              />
            </HStack>
          </FormLayout>

          {((sources?.ga4_bindings?.length ?? 0) > 0 || (sources?.gsc_bindings?.length ?? 0) > 0) && (
            <VStack gap={2}>
              <Divider />
              <Text type="label">Saved Analytics Bindings</Text>
              {[...(sources?.ga4_bindings ?? []), ...(sources?.gsc_bindings ?? [])].map((b) => (
                <Section key={b.id} variant="muted" padding={2}>
                  <HStack justify="between" align="center" gap={2} wrap="wrap">
                    <HStack gap={1.5} align="center" wrap="wrap">
                      <Badge variant="neutral" label={b.binding_type} />
                      <Badge variant="info" label={b.property_key || "default"} />
                      {b.is_primary && <Badge variant="success" label="Primary" />}
                      <Text type="code">{b.external_id}</Text>
                    </HStack>
                    <Button
                      variant="ghost"
                      size="sm"
                      isIconOnly
                      label={`Delete binding ${b.id}`}
                      icon={<Icon icon={Trash2} size="xsm" />}
                      onClick={() => void handleDeleteBinding(b.id)}
                    />
                  </HStack>
                </Section>
              ))}
            </VStack>
          )}
        </VStack>
      </Card>

      {/* Google Calendar & Master Sheet Bindings */}
      <Card padding={5} elevation="low">
        <VStack gap={4}>
          <HStack justify="between" align="center" gap={2} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={3}>Google Calendar &amp; Master Sheet Bindings</Heading>
              <Text type="supporting" color="secondary">
                Bind or provision the 4-Tab Master Sheet and Goals Calendar for Workspace Ops sync
              </Text>
            </VStack>
            <Button
              variant="secondary"
              size="sm"
              isLoading={busy === "discover_ops"}
              isDisabled={!acctId}
              icon={<Icon icon={Search} size="xsm" />}
              label="Discover Calendars & Sheets"
              onClick={() => void handleDiscoverOps()}
            />
          </HStack>
          <Divider />

          <Grid columns={{ minWidth: 260, max: 2 }} gap={4}>
            <Section variant="muted" padding={4}>
              <VStack gap={2}>
                <Heading level={4}>Provision New Goals Calendar</Heading>
                <TextInput label="Calendar Name" value={newCalName} onChange={setNewCalName} />
                <Button
                  variant="secondary"
                  size="sm"
                  isLoading={busy === "create_cal"}
                  icon={<Icon icon={Calendar} size="xsm" />}
                  label="Create & Bind Calendar"
                  onClick={() => void handleCreateCal()}
                />
              </VStack>
            </Section>

            <Section variant="muted" padding={4}>
              <VStack gap={2}>
                <Heading level={4}>Provision New 4-Tab Master Sheet</Heading>
                <TextInput label="Spreadsheet Title" value={newSheetName} onChange={setNewSheetName} />
                <Button
                  variant="secondary"
                  size="sm"
                  isLoading={busy === "create_sheet"}
                  icon={<Icon icon={Plus} size="xsm" />}
                  label="Create & Bind Master Sheet"
                  onClick={() => void handleCreateSheet()}
                />
              </VStack>
            </Section>
          </Grid>

          <FormLayout>
            <Grid columns={{ minWidth: 200, max: 3 }} gap={3}>
              <Selector
                label="Binding Target"
                options={[
                  { value: "calendar_goals", label: "Google Calendar (Goals)" },
                  { value: "sheet_master", label: "Master Spreadsheet (4 Tabs)" },
                ]}
                value={opsBindingType}
                onChange={(v) => setOpsBindingType(v as "calendar_goals" | "sheet_master")}
              />
              <TextInput
                label="Calendar or Spreadsheet ID"
                value={opsExternalId}
                onChange={setOpsExternalId}
                placeholder="Paste ID or pick discovered..."
              />
              <TextInput
                label="Property Key"
                value={opsPropKey}
                onChange={setOpsPropKey}
                placeholder="default"
              />
            </Grid>

            {opsDiscovered &&
              opsBindingType === "calendar_goals" &&
              opsDiscovered.calendars.length > 0 && (
                <Selector
                  label="Discovered Calendars"
                  options={opsDiscovered.calendars.map((c) => ({
                    value: c.id,
                    label: `${c.summary} (${c.id})`,
                  }))}
                  value={opsExternalId}
                  onChange={(v) => setOpsExternalId(v || "")}
                />
              )}

            {opsDiscovered &&
              opsBindingType === "sheet_master" &&
              opsDiscovered.spreadsheets.length > 0 && (
                <Selector
                  label="Discovered Spreadsheets"
                  options={opsDiscovered.spreadsheets.map((s) => ({
                    value: s.id,
                    label: `${s.name} (${s.id})`,
                  }))}
                  value={opsExternalId}
                  onChange={(v) => setOpsExternalId(v || "")}
                />
              )}

            <HStack justify="between" align="center" wrap="wrap" gap={2}>
              <CheckboxInput
                label="Primary binding for this type"
                value={opsIsPrimary}
                onChange={setOpsIsPrimary}
              />
              <Button
                variant="primary"
                size="sm"
                isLoading={busy === "save_ops"}
                isDisabled={!acctId || !opsExternalId.trim()}
                label="Save Calendar / Sheet Binding"
                onClick={() => void handleSaveOpsBinding()}
              />
            </HStack>
          </FormLayout>

          {(opsStatus?.bindings.length ?? 0) === 0 ? (
            <EmptyState title="No Calendar or Sheet Bindings Saved" isCompact />
          ) : (
            <VStack gap={1.5}>
              <Divider />
              <Text type="label">Saved Calendar &amp; Sheet Bindings</Text>
              {opsStatus!.bindings.map((b) => (
                <Section key={b.id} variant="muted" padding={2}>
                  <HStack justify="between" align="center" gap={2} wrap="wrap">
                    <HStack gap={2} align="center" wrap="wrap">
                      <Badge variant="neutral" label={b.binding_type} />
                      <Badge variant="info" label={b.property_key || "default"} />
                      {b.is_primary && <Badge variant="success" label="Primary" />}
                      <Text type="code">{b.external_id}</Text>
                      {b.last_synced_at && (
                        <Link
                          href={
                            b.binding_type === "calendar_goals"
                              ? `https://calendar.google.com/calendar/r?cid=${encodeURIComponent(b.external_id)}`
                              : `https://docs.google.com/spreadsheets/d/${encodeURIComponent(b.external_id)}`
                          }
                          isExternalLink
                        >
                          Open
                        </Link>
                      )}
                    </HStack>
                    <Button
                      variant="ghost"
                      size="sm"
                      isIconOnly
                      label={`Delete binding ${b.id}`}
                      icon={<Icon icon={Trash2} size="xsm" />}
                      onClick={() => void handleDeleteBinding(b.id)}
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
