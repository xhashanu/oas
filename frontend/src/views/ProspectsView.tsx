import React, { useEffect, useMemo, useState } from "react";
import { ColumnDef } from "@tanstack/react-table";
import {
  CheckCircle2,
  Compass,
  MailPlus,
  Monitor,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { ClickableCard } from "@astryxdesign/core/ClickableCard";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { api, Prospect, VerifierStatusResponse } from "../api/client";
import { DataTable } from "../components/DataTable";
import { DataTableViewOptions } from "../components/DataTableViewOptions";
import { Sheet } from "../components/Sheet";
import { formatTime, LoadingState, StatusBadge } from "../components/ui";
import { useViewOptions } from "../hooks/useViewOptions";

const STATUS_OPTIONS = [
  { value: "all", label: "All Statuses" },
  { value: "qualified", label: "Qualified" },
  { value: "needs_review", label: "Needs Review" },
  { value: "drafted", label: "Drafted" },
  { value: "contacted", label: "Contacted" },
  { value: "replied", label: "Replied" },
  { value: "won", label: "Won" },
  { value: "suppressed", label: "Suppressed" },
];

const VERIFICATION_OPTIONS = [
  { value: "all", label: "All Verification" },
  { value: "verified", label: "Verified" },
  { value: "risky", label: "Risky" },
  { value: "guess", label: "Guess" },
  { value: "unverified", label: "Unverified" },
  { value: "invalid", label: "Invalid" },
];

const DISCOVERY_MODE_OPTIONS = [
  { value: "all", label: "All Modes" },
  { value: "broken_link", label: "Broken Link" },
  { value: "brand_mention", label: "Brand Mention" },
  { value: "competitor_resource", label: "Competitor Resource" },
  { value: "topic_match", label: "Topic Match" },
];

const MODE_LABELS: Record<string, string> = {
  broken_link: "Broken Link",
  brand_mention: "Brand Mention",
  competitor_resource: "Competitor Resource",
  topic_match: "Topic Match",
};

const PROSPECT_COLUMNS_META = [
  { id: "domain", label: "Domain & Page" },
  { id: "discovery_mode", label: "Discovery Mode" },
  { id: "contact_email", label: "Contact" },
  { id: "email_verification_status", label: "Verification" },
  { id: "deliverability_score", label: "Deliverability" },
  { id: "broken_url", label: "Target / Match" },
  { id: "status", label: "Status" },
];

const PROSPECT_PRESETS = [
  { id: "ready_to_send", label: "Ready to Send" },
  { id: "high_conf_mailto", label: "High-Conf Mailto" },
  { id: "brand_mentions", label: "Brand Mentions" },
  { id: "needs_verification", label: "Needs Verification" },
];

export function ProspectsView({
  onNotify,
  onNavigate,
  onOpenSeoAudit,
  onOpenLiveBrowser,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  onOpenSeoAudit?: (url: string) => void;
  onOpenLiveBrowser?: (url: string) => void;
}) {
  const [statusFilter, setStatusFilter] = useState("all");
  const [verifFilter, setVerifFilter] = useState("all");
  const [modeFilter, setModeFilter] = useState("all");
  const viewOpts = useViewOptions("oas.view.prospects", { density: "compact", layout: "table" });
  const [prospects, setProspects] = useState<Prospect[]>([]);
  const [total, setTotal] = useState(0);
  const [verifierStatus, setVerifierStatus] = useState<VerifierStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [verifying, setVerifying] = useState(false);

  const [showAdd, setShowAdd] = useState(false);
  const [selectedProspect, setSelectedProspect] = useState<Prospect | null>(null);
  const [emailEdit, setEmailEdit] = useState("");
  const [busyId, setBusyId] = useState<number | null>(null);
  const [newForm, setNewForm] = useState({
    target_url: "",
    contact_email: "",
    contact_name: "",
    broken_url: "",
    suggested_tool_url: "",
    page_section: "",
    anchor_text: "",
  });

  const load = async () => {
    setLoading(true);
    try {
      const [pRes, vRes] = await Promise.all([
        api.listProspects({
          status: statusFilter,
          verification_status: verifFilter,
          discovery_mode: modeFilter,
          limit: 200,
        }),
        api.getVerifierStatus().catch(() => null),
      ]);
      setProspects(pRes.prospects);
      setTotal(pRes.total);
      if (vRes) setVerifierStatus(vRes);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load prospects", "error");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [statusFilter, verifFilter, modeFilter]);

  const displayedProspects = useMemo(() => {
    const preset = viewOpts.options.activePreset;
    if (!preset) return prospects;
    if (preset === "ready_to_send") {
      return prospects.filter(
        (p) =>
          p.email_verification_status === "verified" &&
          (p.status === "qualified" || p.status === "needs_review")
      );
    }
    if (preset === "high_conf_mailto") {
      return prospects.filter(
        (p) =>
          p.contact_source === "mailto" &&
          (p.deliverability_score ?? 0) >= 0.75
      );
    }
    if (preset === "brand_mentions") {
      return prospects.filter((p) => p.discovery_mode === "brand_mention");
    }
    if (preset === "needs_verification") {
      return prospects.filter(
        (p) =>
          !p.email_verification_status ||
          p.email_verification_status === "guess" ||
          p.email_verification_status === "unverified"
      );
    }
    return prospects;
  }, [prospects, viewOpts.options.activePreset]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.createProspect({
        target_url: newForm.target_url.trim(),
        contact_email: newForm.contact_email.trim() || null,
        contact_name: newForm.contact_name.trim() || null,
        broken_url: newForm.broken_url.trim() || null,
        suggested_tool_url: newForm.suggested_tool_url.trim() || null,
        page_section: newForm.page_section.trim() || null,
        anchor_text: newForm.anchor_text.trim() || null,
      });
      onNotify("Prospect created cleanly");
      setShowAdd(false);
      setNewForm({
        target_url: "",
        contact_email: "",
        contact_name: "",
        broken_url: "",
        suggested_tool_url: "",
        page_section: "",
        anchor_text: "",
      });
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to create prospect", "error");
    }
  };

  const handlePromoteContact = async (prospectId: number, email: string) => {
    setBusyId(prospectId);
    try {
      const updated = await api.promoteProspectContact(prospectId, email);
      setSelectedProspect(updated);
      setEmailEdit(updated.contact_email || "");
      onNotify(`Promoted '${email}' to primary contact`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to promote contact", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleVerifyPending = async (ids?: number[]) => {
    setVerifying(true);
    try {
      const res = await api.verifyProspectsBatch({
        prospect_ids: ids,
        limit: ids ? ids.length : 25,
      });
      onNotify(
        `Verification batch done: ${res.summary.verified} verified, ${res.summary.risky} risky, ${res.summary.guess} guess, ${res.summary.invalid} invalid`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Batch verification failed", "error");
    } finally {
      setVerifying(false);
    }
  };

  const handleVerifyOne = async (prospect: Prospect, force = true) => {
    setBusyId(prospect.id);
    try {
      const updated = await api.verifyProspect(prospect.id, force);
      onNotify(
        `${prospect.contact_email ?? prospect.domain}: ${
          updated.email_verification_status ?? "updated"
        } via ${updated.email_verification_provider ?? "mx"}`
      );
      setSelectedProspect(updated);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Verification failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleGenerateDraft = async (prospect: Prospect) => {
    setBusyId(prospect.id);
    try {
      await api.createDraft({ prospect_id: prospect.id });
      onNotify(`Draft queued in Drafts tab for ${prospect.domain}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Draft creation blocked or failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleBulkDraftVerified = async (rows: Prospect[], clearSelection: () => void) => {
    const eligible = rows.filter(
      (r) => r.contact_email && r.email_verification_status === "verified"
    );
    const skipped = rows.length - eligible.length;
    if (eligible.length === 0) {
      onNotify("No verified contacts in selection. Verify emails before drafting.", "error");
      return;
    }
    let okCount = 0;
    for (const r of eligible) {
      try {
        await api.createDraft({ prospect_id: r.id });
        okCount += 1;
      } catch {
        // continue with remaining eligible verified prospects
      }
    }
    onNotify(
      `Created ${okCount} draft(s) for verified contacts${
        skipped > 0 ? ` (${skipped} unverified/non-verified skipped)` : ""
      }`
    );
    clearSelection();
    await load();
  };

  const handleSaveEmail = async (prospect: Prospect) => {
    setBusyId(prospect.id);
    try {
      const updated = await api.updateProspect(prospect.id, {
        contact_email: emailEdit.trim() || undefined,
      });
      setSelectedProspect(updated);
      onNotify("Contact email updated");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Email update failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const handleSendToContactForm = async (prospect: Prospect) => {
    setBusyId(prospect.id);
    try {
      const res = await api.sendProspectToContactForm(prospect.id);
      onNotify(
        res.created
          ? `Promoted ${prospect.domain} to Funnel 2 (Action #${res.action.id})`
          : `Already queued in Funnel 2 (Action #${res.action.id})`
      );
      setSelectedProspect(null);
      onNavigate("backlinks");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to promote to Funnel 2", "error");
    } finally {
      setBusyId(null);
    }
  };

  const counts = verifierStatus?.prospect_counts ?? {};

  const columns: ColumnDef<Prospect, unknown>[] = [
    {
      accessorKey: "domain",
      header: "Domain & Page",
      cell: ({ row }) => {
        const p = row.original;
        return (
          <VStack gap={0.5} maxWidth={260}>
            <Text type="label">{p.domain}</Text>
            <div onClick={(e) => e.stopPropagation()}>
              <Link href={p.target_url} isExternalLink>
                {p.target_url}
              </Link>
            </div>
            {p.page_section && (
              <Text type="supporting" color="secondary" maxLines={1}>
                {p.page_section} {p.anchor_text ? `· "${p.anchor_text}"` : ""}
              </Text>
            )}
          </VStack>
        );
      },
    },
    {
      accessorKey: "discovery_mode",
      header: "Discovery Mode",
      cell: ({ row }) => {
        const mode = row.original.discovery_mode || "broken_link";
        const variant: "info" | "warning" | "success" | "neutral" =
          mode === "brand_mention"
            ? "info"
            : mode === "competitor_resource"
              ? "warning"
              : mode === "topic_match"
                ? "success"
                : "neutral";
        return <Badge variant={variant} label={MODE_LABELS[mode] ?? mode} />;
      },
    },
    {
      accessorKey: "contact_email",
      header: "Contact",
      cell: ({ row }) => {
        const p = row.original;
        return (
          <VStack gap={0.5}>
            <Text type="body">{p.contact_email || "Missing"}</Text>
            <Text type="supporting" color="secondary">
              {p.contact_name ? `${p.contact_name} · ` : ""}
              {p.contact_source}
            </Text>
          </VStack>
        );
      },
    },
    {
      accessorKey: "email_verification_status",
      header: "Sellbird Verification",
      cell: ({ row }) => {
        const p = row.original;
        const vStatus = p.email_verification_status || "unverified";
        return (
          <VStack gap={1}>
            <HStack gap={1.5} align="center" wrap="nowrap">
              <StatusBadge status={vStatus} />
              {p.email_mx_provider && <Badge variant="neutral" label={p.email_mx_provider} />}
              {p.email_is_catch_all && <Badge variant="warning" label="catch-all" />}
            </HStack>
            {p.email_verification_provider && (
              <Text type="supporting" color="secondary">
                via {p.email_verification_provider}
              </Text>
            )}
          </VStack>
        );
      },
    },
    {
      accessorKey: "deliverability_score",
      header: "Deliverability",
      cell: ({ row }) => {
        const score = Number(row.original.deliverability_score ?? 0);
        const pct = Math.round(score * 100);
        return (
          <VStack gap={0.5} width={120}>
            <ProgressBar
              label="Deliverability score"
              isLabelHidden
              value={pct}
              max={100}
              hasValueLabel
              formatValueLabel={(v) => `${v}%`}
              variant={pct >= 75 ? "success" : pct >= 45 ? "warning" : "neutral"}
            />
          </VStack>
        );
      },
    },
    {
      accessorKey: "broken_url",
      header: "Broken Link / Match",
      cell: ({ row }) => {
        const p = row.original;
        return (
          <VStack gap={0.5} maxWidth={220}>
            <Text type="supporting" color="secondary" maxLines={1}>
              {p.broken_url || "—"} {p.broken_http_status ? `(${p.broken_http_status})` : ""}
            </Text>
            {p.suggested_tool_url && (
              <Text type="supporting" color="primary" maxLines={1}>
                &rarr; {p.suggested_tool_url}
              </Text>
            )}
          </VStack>
        );
      },
    },
    {
      accessorKey: "status",
      header: "Status",
      cell: ({ row }) => <StatusBadge status={row.original.status} />,
    },
    {
      id: "actions",
      header: "Actions",
      cell: ({ row }) => {
        const p = row.original;
        return (
          <div onClick={(e) => e.stopPropagation()}>
            <HStack justify="end" gap={1.5} wrap="nowrap">
              <Button
                variant="secondary"
                size="sm"
                icon={<ShieldCheck className="w-3 h-3" />}
                label="Verify"
                isDisabled={!p.contact_email || busyId === p.id}
                onClick={() => void handleVerifyOne(p, true)}
              />
              <Button
                variant="primary"
                size="sm"
                label="Draft"
                isDisabled={!p.contact_email || busyId === p.id}
                onClick={() => void handleGenerateDraft(p)}
              />
            </HStack>
          </div>
        );
      },
    },
  ];

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        <LayoutHeader hasDivider>
          <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={1}>Prospects &amp; Sellbird Verification</Heading>
              <Text type="supporting" color="secondary">
                4-tier email deliverability pipeline, bulk verification, and prospect inspector drawer
              </Text>
            </VStack>
            <HStack gap={2} align="center" wrap="wrap">
              <Button
                variant="secondary"
                size="sm"
                isLoading={verifying}
                isDisabled={verifying}
                icon={<ShieldCheck className="w-3.5 h-3.5" />}
                label={verifying ? "Verifying..." : "Verify Pending"}
                onClick={() => void handleVerifyPending()}
              />
              <Button
                variant="primary"
                size="sm"
                icon={<Plus className="w-3.5 h-3.5" />}
                label="Add Prospect"
                onClick={() => setShowAdd(true)}
              />
              <Button
                variant="ghost"
                size="sm"
                isIconOnly
                label="Refresh prospects"
                icon={<RefreshCw className="w-3.5 h-3.5" />}
                onClick={() => void load()}
              />
            </HStack>
          </HStack>
        </LayoutHeader>
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={5}>
            {/* Verification Pipeline Bucket Strip */}
            <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
              {(["verified", "risky", "guess", "unverified", "invalid"] as const).map((bucket) => {
                const isActive = verifFilter === bucket;
                return (
                  <ClickableCard
                    key={bucket}
                    label={`Filter by ${bucket} prospects`}
                    padding={3}
                    variant={isActive ? "muted" : "default"}
                    elevation={isActive ? "med" : "low"}
                    onClick={() => setVerifFilter(isActive ? "all" : bucket)}
                  >
                    <HStack justify="between" align="center">
                      <StatusBadge status={bucket} />
                      <Text type="large" weight="bold" hasTabularNumbers>
                        {counts[bucket] ?? 0}
                      </Text>
                    </HStack>
                  </ClickableCard>
                );
              })}
            </div>

            {/* Prospects Table Card */}
            <Card padding={5} elevation="low">
              <VStack gap={4}>
                <HStack justify="between" align="center" wrap="wrap" gap={3}>
                  <Heading level={3}>Prospects ({total})</Heading>
                  <HStack gap={2} align="center" wrap="wrap">
                    <Selector
                      label="Filter by status"
                      isLabelHidden
                      size="sm"
                      width={165}
                      options={STATUS_OPTIONS}
                      value={statusFilter}
                      onChange={(val) => setStatusFilter(val)}
                    />
                    <Selector
                      label="Filter by verification"
                      isLabelHidden
                      size="sm"
                      width={165}
                      options={VERIFICATION_OPTIONS}
                      value={verifFilter}
                      onChange={(val) => setVerifFilter(val)}
                    />
                    <Selector
                      label="Filter by discovery mode"
                      isLabelHidden
                      size="sm"
                      width={175}
                      options={DISCOVERY_MODE_OPTIONS}
                      value={modeFilter}
                      onChange={(val) => setModeFilter(val)}
                    />
                    <DataTableViewOptions
                      density={viewOpts.options.density}
                      onDensityChange={viewOpts.setDensity}
                      layout={viewOpts.options.layout}
                      onLayoutChange={viewOpts.setLayout}
                      columns={PROSPECT_COLUMNS_META}
                      columnVisibility={viewOpts.options.columnVisibility}
                      onToggleColumn={viewOpts.toggleColumn}
                      presets={PROSPECT_PRESETS}
                      activePreset={viewOpts.options.activePreset}
                      onSelectPreset={viewOpts.setActivePreset}
                      onReset={viewOpts.resetOptions}
                    />
                  </HStack>
                </HStack>

                <Divider />

                {loading ? (
                  <LoadingState text="Loading prospects & verification state..." />
                ) : viewOpts.options.layout === "cards" ? (
                  <Grid columns={{ minWidth: 290, max: 3 }} gap={3}>
                    {displayedProspects.map((p) => (
                      <ClickableCard
                        key={p.id}
                        label={`Inspect prospect ${p.domain}`}
                        padding={4}
                        elevation="low"
                        onClick={() => {
                          setSelectedProspect(p);
                          setEmailEdit(p.contact_email || "");
                        }}
                      >
                        <VStack gap={2}>
                          <HStack justify="between" align="center" gap={2}>
                            <Text type="label" maxLines={1}>
                              {p.domain}
                            </Text>
                            <StatusBadge status={p.status} />
                          </HStack>
                          <Text type="supporting" color="secondary" maxLines={1}>
                            {p.contact_email || "No email"} · {p.contact_source}
                          </Text>
                          <HStack gap={1.5} align="center" wrap="wrap">
                            <StatusBadge status={p.email_verification_status || "unverified"} />
                            <Badge
                              variant="neutral"
                              label={MODE_LABELS[p.discovery_mode || "broken_link"] ?? "Broken Link"}
                            />
                            <Badge
                              variant="info"
                              label={`${Math.round((p.deliverability_score ?? 0) * 100)}%`}
                            />
                          </HStack>
                        </VStack>
                      </ClickableCard>
                    ))}
                  </Grid>
                ) : (
                  <DataTable
                    data={displayedProspects}
                    columns={columns}
                    density={viewOpts.tableDensity}
                    columnVisibility={viewOpts.options.columnVisibility}
                    onColumnVisibilityChange={viewOpts.setColumnVisibility}
                    enableRowSelection
                    getRowId={(r) => String(r.id)}
                    searchPlaceholder="Search domain, email, or anchor text..."
                    onRowClick={(p) => {
                      setSelectedProspect(p);
                      setEmailEdit(p.contact_email || "");
                    }}
                    renderBulkActions={(selectedRows, clear) => (
                      <HStack gap={1.5} align="center" wrap="wrap">
                        <Button
                          size="sm"
                          variant="secondary"
                          isLoading={verifying}
                          isDisabled={verifying}
                          icon={<ShieldCheck className="w-3 h-3" />}
                          label="Verify Selected"
                          onClick={() => void handleVerifyPending(selectedRows.map((r) => r.id))}
                        />
                        <Button
                          size="sm"
                          variant="primary"
                          icon={<MailPlus className="w-3 h-3" />}
                          label="Draft Verified Only"
                          onClick={() => void handleBulkDraftVerified(selectedRows, clear)}
                        />
                      </HStack>
                    )}
                    emptyMessage="No prospects match these filters."
                  />
                )}
              </VStack>
            </Card>
          </VStack>

          {/* Add Prospect Modal Dialog */}
          <Dialog
            isOpen={showAdd}
            onOpenChange={setShowAdd}
            width={560}
            purpose="form"
            padding={0}
          >
            <form onSubmit={(e) => void handleCreate(e)}>
              <Layout
                height="auto"
                header={
                  <DialogHeader
                    title="Add Prospect"
                    subtitle="Register a resource page and replacement link target"
                    onOpenChange={setShowAdd}
                    hasDivider
                  />
                }
                content={
                  <LayoutContent padding={4}>
                    <FormLayout>
                      <TextInput
                        label="Target Page URL"
                        isRequired
                        type="url"
                        placeholder="https://example.org/resources"
                        value={newForm.target_url}
                        onChange={(val) => setNewForm({ ...newForm, target_url: val })}
                      />
                      <TextInput
                        label="Contact Email"
                        type="email"
                        placeholder="editor@example.org"
                        value={newForm.contact_email}
                        onChange={(val) => setNewForm({ ...newForm, contact_email: val })}
                      />
                      <TextInput
                        label="Contact Name"
                        placeholder="Alex Rivera"
                        value={newForm.contact_name}
                        onChange={(val) => setNewForm({ ...newForm, contact_name: val })}
                      />
                      <TextInput
                        label="Broken URL"
                        type="url"
                        placeholder="https://dead-site.org/tool"
                        value={newForm.broken_url}
                        onChange={(val) => setNewForm({ ...newForm, broken_url: val })}
                      />
                      <TextInput
                        label="Suggested Replacement Tool URL"
                        type="url"
                        placeholder="https://toolbox24.org/..."
                        value={newForm.suggested_tool_url}
                        onChange={(val) => setNewForm({ ...newForm, suggested_tool_url: val })}
                      />
                    </FormLayout>
                  </LayoutContent>
                }
                footer={
                  <LayoutFooter hasDivider>
                    <HStack justify="end" gap={2}>
                      <Button
                        variant="secondary"
                        label="Cancel"
                        onClick={() => setShowAdd(false)}
                      />
                      <Button
                        type="submit"
                        variant="primary"
                        label="Save Prospect"
                        isDisabled={!newForm.target_url.trim()}
                      />
                    </HStack>
                  </LayoutFooter>
                }
              />
            </form>
          </Dialog>

          {/* Slide-over Prospect Inspector Drawer */}
          <Sheet
            open={Boolean(selectedProspect)}
            onOpenChange={(open) => {
              if (!open) setSelectedProspect(null);
            }}
            title={selectedProspect ? selectedProspect.domain : "Prospect"}
            subtitle={selectedProspect?.target_url}
          >
            {selectedProspect && (
              <VStack gap={4}>
                <HStack justify="between" align="center" wrap="wrap" gap={2}>
                  <HStack gap={2} align="center">
                    <StatusBadge status={selectedProspect.status} />
                    <StatusBadge status={selectedProspect.email_verification_status || "unverified"} />
                  </HStack>
                  <HStack gap={2} align="center" wrap="wrap">
                    {onOpenSeoAudit && (
                      <Button
                        variant="secondary"
                        size="sm"
                        icon={<Sparkles className="w-3 h-3" />}
                        label="Audit Target Page"
                        onClick={() => {
                          const url = selectedProspect.target_url;
                          setSelectedProspect(null);
                          onOpenSeoAudit(url);
                          onNavigate("seo_studio");
                        }}
                      />
                    )}
                    {onOpenLiveBrowser && (
                      <Button
                        variant="secondary"
                        size="sm"
                        icon={<Monitor className="w-3 h-3" />}
                        label="Open in Live Browser"
                        onClick={() => {
                          const url = selectedProspect.target_url;
                          setSelectedProspect(null);
                          onOpenLiveBrowser(url);
                        }}
                      />
                    )}
                    {(() => {
                      let hasFormUrl = false;
                      if (selectedProspect.notes && selectedProspect.notes.trim().startsWith("{")) {
                        try {
                          const parsed = JSON.parse(selectedProspect.notes) as {
                            contact_form_urls?: unknown[];
                          };
                          hasFormUrl =
                            Array.isArray(parsed.contact_form_urls) &&
                            parsed.contact_form_urls.length > 0;
                        } catch {
                          hasFormUrl = false;
                        }
                      }
                      if (!hasFormUrl && selectedProspect.status !== "needs_review") return null;
                      return (
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<Compass className="w-3 h-3" />}
                          label="Send to Contact Form Funnel"
                          isDisabled={busyId === selectedProspect.id}
                          onClick={() => void handleSendToContactForm(selectedProspect)}
                        />
                      );
                    })()}
                    <Button
                      variant="primary"
                      size="sm"
                      label="Generate Draft"
                      isDisabled={!selectedProspect.contact_email || busyId === selectedProspect.id}
                      onClick={() => void handleGenerateDraft(selectedProspect)}
                    />
                  </HStack>
                </HStack>

                <Section variant="muted" padding={4}>
                  <VStack gap={3}>
                    <HStack gap={1.5} align="center">
                      {selectedProspect.email_verification_status === "verified" ? (
                        <CheckCircle2 className="w-4 h-4" />
                      ) : (
                        <ShieldAlert className="w-4 h-4" />
                      )}
                      <Heading level={4}>Sellbird 4-Tier Verification Trace</Heading>
                    </HStack>

                    <div className="grid grid-cols-2 gap-2.5">
                      <VStack gap={0}>
                        <Text type="supporting" color="secondary">
                          Provider
                        </Text>
                        <Text type="label">
                          {selectedProspect.email_verification_provider || "Not checked"}
                        </Text>
                      </VStack>
                      <VStack gap={0}>
                        <Text type="supporting" color="secondary">
                          MX Provider
                        </Text>
                        <Text type="label">{selectedProspect.email_mx_provider || "—"}</Text>
                      </VStack>
                      <VStack gap={0}>
                        <Text type="supporting" color="secondary">
                          Catch-All
                        </Text>
                        <Text type="label">
                          {selectedProspect.email_is_catch_all ? "Yes" : "No"}
                        </Text>
                      </VStack>
                      <VStack gap={0}>
                        <Text type="supporting" color="secondary">
                          Verified At
                        </Text>
                        <Text type="label" hasTabularNumbers>
                          {formatTime(selectedProspect.email_verified_at)}
                        </Text>
                      </VStack>
                      <VStack gap={0}>
                        <Text type="supporting" color="secondary">
                          Composite Score
                        </Text>
                        <Text type="label" hasTabularNumbers>
                          {Math.round((selectedProspect.deliverability_score ?? 0) * 100)}% (
                          {selectedProspect.contact_source} ·{" "}
                          {Math.round((selectedProspect.contact_confidence ?? 0) * 100)}%)
                        </Text>
                      </VStack>
                      <VStack gap={0}>
                        <Text type="supporting" color="secondary">
                          Discovery Mode
                        </Text>
                        <Text type="label">
                          {MODE_LABELS[selectedProspect.discovery_mode || "broken_link"] ??
                            selectedProspect.discovery_mode}
                        </Text>
                      </VStack>
                    </div>

                    {selectedProspect.email_verification_detail && (
                      <Section variant="section" padding={2}>
                        <Text type="code">{selectedProspect.email_verification_detail}</Text>
                      </Section>
                    )}

                    <div>
                      <Button
                        variant="secondary"
                        size="sm"
                        isLoading={busyId === selectedProspect.id}
                        isDisabled={!selectedProspect.contact_email || busyId === selectedProspect.id}
                        icon={<ShieldCheck className="w-3.5 h-3.5" />}
                        label="Re-Verify Now (Bypass Cache)"
                        onClick={() => void handleVerifyOne(selectedProspect, true)}
                      />
                    </div>
                  </VStack>
                </Section>

                <Card padding={4} elevation="none">
                  <VStack gap={3}>
                    <Heading level={4}>Contact &amp; Context</Heading>
                    <HStack gap={2} align="end">
                      <div style={{ flex: 1 }}>
                        <TextInput
                          label="Contact Email"
                          size="sm"
                          value={emailEdit}
                          onChange={(val) => setEmailEdit(val)}
                          placeholder="curator@domain.org"
                        />
                      </div>
                      <Button
                        variant="secondary"
                        size="sm"
                        label="Save Email"
                        isDisabled={busyId === selectedProspect.id}
                        onClick={() => void handleSaveEmail(selectedProspect)}
                      />
                    </HStack>

                    <Divider />

                    {selectedProspect.secondary_contacts &&
                      selectedProspect.secondary_contacts.length > 0 && (
                        <>
                          <VStack gap={2}>
                            <Heading level={4}>
                              Secondary Contacts ({selectedProspect.secondary_contacts.length})
                            </Heading>
                            {selectedProspect.secondary_contacts.map((sc) => (
                              <Section key={sc.email} variant="muted" padding={2}>
                                <HStack justify="between" align="center" gap={2} wrap="wrap">
                                  <VStack gap={0}>
                                    <Text type="label">{sc.email}</Text>
                                    <Text type="supporting" color="secondary">
                                      {sc.name ? `${sc.name} · ` : ""}
                                      {sc.source ?? "discovered"}
                                      {typeof sc.confidence === "number"
                                        ? ` · ${Math.round(sc.confidence * 100)}%`
                                        : ""}
                                    </Text>
                                  </VStack>
                                  <Button
                                    variant="secondary"
                                    size="sm"
                                    label="Promote to Primary"
                                    isDisabled={busyId === selectedProspect.id}
                                    onClick={() =>
                                      void handlePromoteContact(selectedProspect.id, sc.email)
                                    }
                                  />
                                </HStack>
                              </Section>
                            ))}
                          </VStack>
                          <Divider />
                        </>
                      )}

                    <VStack gap={1.5}>
                      <Text type="supporting" color="secondary">
                        <strong>Broken URL:</strong> {selectedProspect.broken_url || "—"}
                      </Text>
                      <Text type="supporting" color="secondary">
                        <strong>Suggested Replacement:</strong>{" "}
                        {selectedProspect.suggested_tool_url || "—"}
                      </Text>
                      <Text type="supporting" color="secondary">
                        <strong>Page Section / Anchor:</strong>{" "}
                        {selectedProspect.page_section || "—"} / {selectedProspect.anchor_text || "—"}
                      </Text>
                    </VStack>
                  </VStack>
                </Card>
              </VStack>
            )}
          </Sheet>
        </LayoutContent>
      }
    />
  );
}
