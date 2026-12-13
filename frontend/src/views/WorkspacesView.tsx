import React, { useEffect, useState } from "react";
import {
  CheckCircle2,
  Link2,
  Plus,
  RefreshCw,
  ShieldAlert,
  Trash2,
} from "lucide-react";
import { AlertDialog } from "@astryxdesign/core/AlertDialog";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Collapsible } from "@astryxdesign/core/Collapsible";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { List, ListItem } from "@astryxdesign/core/List";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { ScrollableArea } from "@astryxdesign/core/ScrollableArea";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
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
import { AccountRole, api, AuditItem, WarmupPhase, WorkspaceAccount } from "../api/client";
import { formatTime, StatusBadge } from "../components/ui";

const ROLE_OPTIONS = [
  { value: "outreach", label: "Send outreach emails only" },
  {
    value: "workspace_ops",
    label: "Analytics, Drive, Calendar & read-only Inbox (no sending)",
  },
  { value: "both", label: "Full access (Analytics + send emails)" },
];

const WARMUP_PHASE_OPTIONS = [
  { value: "week_1", label: "week_1 (10 / 24h)" },
  { value: "week_2", label: "week_2 (25 / 24h)" },
  { value: "week_3_plus", label: "week_3_plus (50 / 24h)" },
];

export function WorkspacesView({
  onNotify,
  embedded = false,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  embedded?: boolean;
}) {
  const [workspaces, setWorkspaces] = useState<WorkspaceAccount[]>([]);
  const [agentAudit, setAgentAudit] = useState<AuditItem[]>([]);
  const [showCreate, setShowCreate] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<WorkspaceAccount | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [sweeping, setSweeping] = useState(false);
  const [form, setForm] = useState<{
    label: string;
    email_address: string;
    from_name: string;
    account_role: AccountRole;
    is_trial_account: boolean;
  }>({
    label: "outreach-primary",
    email_address: "",
    from_name: "Ashanul",
    account_role: "outreach",
    is_trial_account: false,
  });

  const load = async () => {
    try {
      const [wRes, aRes] = await Promise.all([api.listWorkspaces(), api.listAudit("agent:mcp")]);
      setWorkspaces(wRes.workspaces);
      setAgentAudit(aRes.items);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load workspaces", "error");
    }
  };

  useEffect(() => {
    void load();
    const hash = window.location.hash;
    if (hash.includes("connected=")) {
      onNotify("Google Workspace OAuth connected and stored in Fernet vault!");
    } else if (hash.includes("oauth_error=")) {
      const msg = decodeURIComponent(hash.split("oauth_error=")[1] ?? "OAuth failed");
      onNotify(`OAuth error: ${msg}`, "error");
    }
  }, []);

  const openCreateForm = () => {
    setForm((prev) => ({
      ...prev,
      label: workspaces.length === 0 ? "outreach-primary" : `gmail-${workspaces.length + 1}`,
      email_address: "",
    }));
    setShowCreate(true);
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const created = await api.createOAuthWorkspace(form);
      setShowCreate(false);
      setForm((prev) => ({
        ...prev,
        label: `gmail-${workspaces.length + 2}`,
        email_address: "",
      }));
      onNotify(`Account '${created.label}' added. Click 'Connect Google Workspace' to sign in.`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to create workspace", "error");
    }
  };

  const handleDeleteConfirm = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      const res = await api.deleteWorkspace(deleteTarget.id);
      const revNote = res.google_revoked
        ? " · Google OAuth grant revoked"
        : "";
      onNotify(
        `Removed Gmail / Workspace account '${deleteTarget.label}' (${deleteTarget.email_address})${revNote}`
      );
      setDeleteTarget(null);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to remove account", "error");
    } finally {
      setDeleting(false);
    }
  };

  const handleTokenHealthSweep = async () => {
    setSweeping(true);
    try {
      const res = await api.sweepWorkspaceTokenHealth(30);
      onNotify(
        `Token health sweep: ${res.checked} checked, ${res.refreshed_count} refreshed, ${res.needs_reauth_count} need re-auth`,
        res.needs_reauth_count > 0 || res.failed_count > 0 ? "error" : "info"
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Token health sweep failed", "error");
    } finally {
      setSweeping(false);
    }
  };

  const handleConnectOAuth = async (id: number) => {
    try {
      const { authorize_url } = await api.getOAuthAuthorizeUrl(id);
      window.location.href = authorize_url;
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "OAuth start failed", "error");
    }
  };

  const handleTest = async (id: number) => {
    try {
      const res = await api.testWorkspace(id);
      onNotify(`Verified ${res.email_address} (historyId ${res.history_id})`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Test connection failed", "error");
    }
  };

  const handleSync = async (id: number) => {
    try {
      const res = await api.syncWorkspace(id);
      onNotify(
        `Synced inbox: ${res.processed} new, ${res.auto_suppressed} opt-outs, ${res.bounces} bounces`
      );
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Inbox sync failed", "error");
    }
  };

  const handlePhaseChange = async (id: number, phase: WarmupPhase) => {
    try {
      await api.updateWorkspace(id, { warmup_phase: phase });
      onNotify(`Updated warmup phase to ${phase}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Update failed", "error");
    }
  };

  const wsActions = (
    <HStack gap={2} align="center">
      <Button
        variant="secondary"
        size="sm"
        isLoading={sweeping}
        isDisabled={sweeping}
        icon={<ShieldAlert className="w-3.5 h-3.5" />}
        label={sweeping ? "Sweeping..." : "Run Token Health Sweep"}
        onClick={() => void handleTokenHealthSweep()}
      />
      <Button
        variant="primary"
        size="sm"
        icon={<Plus className="w-3.5 h-3.5" />}
        label="Add Gmail / Workspace Account"
        onClick={openCreateForm}
      />
      <Button
        variant="ghost"
        size="sm"
        isIconOnly
        label="Refresh workspaces"
        icon={<RefreshCw className="w-3.5 h-3.5" />}
        onClick={() => void load()}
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
                <Heading level={1}>Connected Gmail &amp; Google Workspace Accounts</Heading>
                <Text type="supporting" color="secondary">
                  Tokens encrypted via Fernet (OAS_VAULT_KEY); Hermes never receives raw credentials
                </Text>
              </VStack>
              {wsActions}
            </HStack>
          </LayoutHeader>
        )
      }
      content={
        <LayoutContent padding={0}>
          {embedded && <HStack justify="end">{wsActions}</HStack>}
          <VStack gap={5}>
            {/* Accounts list */}
            <VStack gap={4}>
              {workspaces.map((ws) => {
                const expMs = ws.token_expires_at ? Date.parse(ws.token_expires_at) : NaN;
                const minsLeft = Number.isFinite(expMs) ? Math.round((expMs - Date.now()) / 60000) : null;
                let tokenLabel = "Healthy";
                let tokenVariant: "info" | "warning" | "error" | "neutral" = "info";
                if (ws.status === "needs_reauth") {
                  tokenLabel = "Needs Re-auth";
                  tokenVariant = "error";
                } else if (ws.auth_type === "oauth2_internal") {
                  if (minsLeft === null) {
                    tokenLabel = "No Expiry Recorded";
                    tokenVariant = "warning";
                  } else if (minsLeft <= 0) {
                    tokenLabel = "Token Expired";
                    tokenVariant = "warning";
                  } else if (minsLeft <= 30) {
                    tokenLabel = `Expiring < 30m (${minsLeft}m)`;
                    tokenVariant = "warning";
                  } else {
                    tokenLabel = `Healthy (${minsLeft}m)`;
                    tokenVariant = "info";
                  }
                } else {
                  tokenLabel = "Service Account";
                  tokenVariant = "neutral";
                }
                return (
                <Card key={ws.id} padding={5} elevation="low">
                  <VStack gap={3}>
                    <HStack justify="between" align="start" gap={3} wrap="wrap">
                      <VStack gap={1}>
                        <HStack gap={2} align="center" wrap="wrap">
                          <Heading level={3}>{ws.label}</Heading>
                          <StatusBadge value={ws.status} />
                          <Badge variant={tokenVariant} label={`Token: ${tokenLabel}`} />
                          <Badge variant="neutral" label={`role: ${ws.account_role}`} />
                          <Badge variant="neutral" label={ws.auth_type} />
                        </HStack>
                        <Text type="supporting" color="secondary">
                          {ws.from_name} &lt;{ws.email_address}&gt; · Last sync:{" "}
                          {formatTime(ws.last_synced_at)}
                        </Text>
                      </VStack>

                      <HStack gap={2} align="center" wrap="wrap">
                        {ws.missing_scopes && ws.missing_scopes.length > 0 && (
                          <Button
                            variant="secondary"
                            size="sm"
                            icon={<ShieldAlert className="w-3.5 h-3.5" />}
                            label={`Upgrade Scopes (${ws.missing_scopes.length})`}
                            onClick={() => void handleConnectOAuth(ws.id)}
                          />
                        )}
                        <Button
                          variant="primary"
                          size="sm"
                          icon={<Link2 className="w-3.5 h-3.5" />}
                          label="Connect Google Workspace"
                          onClick={() => void handleConnectOAuth(ws.id)}
                        />
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<CheckCircle2 className="w-3.5 h-3.5" />}
                          label="Test"
                          onClick={() => void handleTest(ws.id)}
                        />
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<RefreshCw className="w-3.5 h-3.5" />}
                          label="Sync Inbox"
                          onClick={() => void handleSync(ws.id)}
                        />
                        <Button
                          variant="destructive"
                          size="sm"
                          icon={<Trash2 className="w-3.5 h-3.5" />}
                          label="Remove"
                          onClick={() => setDeleteTarget(ws)}
                        />
                      </HStack>
                    </HStack>

                    {ws.missing_scopes && ws.missing_scopes.length > 0 && (
                      <Banner
                        status="warning"
                        container="card"
                        title="Missing Google OAuth Scopes"
                        description={ws.missing_scopes
                          .map((sc) => sc.replace("https://www.googleapis.com/auth/", ""))
                          .join(", ")}
                      />
                    )}

                    <Divider />

                    <Grid columns={{ minWidth: 260, max: 2 }} gap={4} align="center">
                      <ProgressBar
                        label="Daily Email Limit (24h)"
                        value={ws.sent_last_24h}
                        max={Math.max(1, ws.daily_cap)}
                        hasValueLabel
                        formatValueLabel={(v, m) => `${v} / ${m} sent`}
                        variant={ws.sent_last_24h >= ws.daily_cap ? "warning" : "accent"}
                      />

                      <HStack justify="between" align="center" gap={3}>
                        <Text type="label">Warmup Stage</Text>
                        <Selector
                          label={`Warmup phase for ${ws.label}`}
                          isLabelHidden
                          size="sm"
                          width={200}
                          options={WARMUP_PHASE_OPTIONS}
                          value={ws.warmup_phase}
                          onChange={(val) => void handlePhaseChange(ws.id, val as WarmupPhase)}
                        />
                      </HStack>
                    </Grid>

                    <HStack gap={1.5} wrap="wrap">
                      {ws.scopes.map((sc) => (
                        <Badge
                          key={sc}
                          variant="neutral"
                          label={sc.replace("https://www.googleapis.com/auth/", "")}
                        />
                      ))}
                      {ws.missing_scopes?.map((sc) => (
                        <Badge
                          key={`missing-${sc}`}
                          variant="warning"
                          label={`missing: ${sc.replace("https://www.googleapis.com/auth/", "")}`}
                        />
                      ))}
                    </HStack>
                  </VStack>
                </Card>
                );
              })}

              {workspaces.length === 0 && (
                <Card padding={6} elevation="low">
                  <EmptyState
                    title="No Workspace accounts registered yet"
                    description="Register your primary Google Workspace or Gmail account to unlock outreach & Growth Ops."
                    actions={
                      <Button
                        variant="primary"
                        icon={<Plus className="w-3.5 h-3.5" />}
                        label="Add Account"
                        onClick={openCreateForm}
                      />
                    }
                    isCompact
                  />
                </Card>
              )}
            </VStack>

            {/* Connected Assistant Activity & Developer Setup */}
            <Grid columns={{ minWidth: 340, max: 2 }} gap={5}>
              <Card padding={5} elevation="low">
                <VStack gap={3}>
                  <VStack gap={0.5}>
                    <Heading level={3}>Assistant Tool Activity</Heading>
                    <Text type="supporting" color="secondary">
                      Recent actions triggered by connected automation agents
                    </Text>
                  </VStack>
                  <Divider />
                  <ScrollableArea axis="both" height={300} label="Assistant tool activity table">
                    <Table density="compact" dividers="rows" hasHover>
                      <TableHeader>
                        <TableRow isHeaderRow>
                          <TableHeaderCell>Action</TableHeaderCell>
                          <TableHeaderCell>Target</TableHeaderCell>
                          <TableHeaderCell>When</TableHeaderCell>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {agentAudit.map((item) => (
                          <TableRow key={item.id}>
                            <TableCell>
                              <Text type="label">{item.action}</Text>
                            </TableCell>
                            <TableCell>
                              <Text type="code" color="secondary">
                                {item.entity_type} #{item.entity_id} · {item.correlation_id}
                              </Text>
                            </TableCell>
                            <TableCell>
                              <Text type="supporting" color="secondary" hasTabularNumbers>
                                {formatTime(item.created_at)}
                              </Text>
                            </TableCell>
                          </TableRow>
                        ))}
                        {agentAudit.length === 0 && (
                          <TableRow>
                            <TableCell colSpan={3}>
                              <EmptyState
                                title="No connected agent activity logged yet"
                                isCompact
                              />
                            </TableCell>
                          </TableRow>
                        )}
                      </TableBody>
                    </Table>
                  </ScrollableArea>
                </VStack>
              </Card>

              <Card padding={5} elevation="low">
                <VStack gap={3}>
                  <VStack gap={0.5}>
                    <Heading level={3}>Google Account Setup Checklist</Heading>
                    <Text type="supporting" color="secondary">
                      Steps required once when connecting a new Google Workspace domain
                    </Text>
                  </VStack>
                  <Divider />
                  <Collapsible
                    trigger={<Text type="label">Technical setup steps (for initial configuration)</Text>}
                    defaultIsOpen={false}
                  >
                    <List hasDividers density="balanced" edge="flush">
                      <ListItem
                        label="1. Enable Google APIs"
                        description="In Google Cloud Console, enable Gmail, Drive, Calendar, Sheets, Google Analytics Data API, and Search Console API."
                      />
                      <ListItem
                        label="2. Internal consent screen"
                        description="Set OAuth Consent Screen User Type to Internal if using your own Workspace domain."
                      />
                      <ListItem
                        label="3. Redirect web address"
                        description={`${window.location.origin}/api/v1/workspaces/oauth/callback`}
                      />
                      <ListItem
                        label="4. Email deliverability records"
                        description="Enable 2048-bit DKIM, SPF, and DMARC in your domain DNS before sending cold outreach."
                      />
                    </List>
                  </Collapsible>
                </VStack>
              </Card>
            </Grid>
          </VStack>

          {/* Add Workspace Dialog */}
          <Dialog
            isOpen={showCreate}
            onOpenChange={setShowCreate}
            width={560}
            purpose="form"
            padding={0}
          >
            <form onSubmit={(e) => void handleCreate(e)}>
              <Layout
                height="auto"
                header={
                  <DialogHeader
                    title="Add Gmail / Google Workspace Account"
                    subtitle="Create a slot and authorize via Google OAuth 2.0"
                    onOpenChange={setShowCreate}
                    hasDivider
                  />
                }
                content={
                  <LayoutContent padding={4}>
                    <FormLayout>
                      <TextInput
                        label="Unique Label"
                        isRequired
                        placeholder="outreach-1, gmail-sales"
                        value={form.label}
                        onChange={(val) => setForm({ ...form, label: val })}
                      />
                      <TextInput
                        label="Gmail or Google Workspace Email"
                        type="email"
                        isRequired
                        placeholder="founder@domain.com"
                        value={form.email_address}
                        onChange={(val) => setForm({ ...form, email_address: val })}
                      />
                      <TextInput
                        label="Sender Display Name (RFC 5322)"
                        isRequired
                        value={form.from_name}
                        onChange={(val) => setForm({ ...form, from_name: val })}
                      />
                      <Selector
                        label="Account Role"
                        options={ROLE_OPTIONS}
                        value={form.account_role}
                        onChange={(val) => setForm({ ...form, account_role: val as AccountRole })}
                      />
                      <CheckboxInput
                        label="Google Workspace Trial Account (500/day hard ceiling)"
                        value={form.is_trial_account}
                        onChange={(checked) => setForm({ ...form, is_trial_account: checked })}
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
                        onClick={() => setShowCreate(false)}
                      />
                      <Button
                        type="submit"
                        variant="primary"
                        label="Save Slot"
                        isDisabled={!form.label.trim() || !form.email_address.trim()}
                      />
                    </HStack>
                  </LayoutFooter>
                }
              />
            </form>
          </Dialog>

          {/* Delete Account Confirmation */}
          <AlertDialog
            isOpen={deleteTarget !== null}
            onOpenChange={(open) => {
              if (!open) setDeleteTarget(null);
            }}
            title={`Remove "${deleteTarget?.label ?? ""}"?`}
            description={`Attempts Google OAuth token revocation via oauth2.googleapis.com/revoke, deletes Fernet Vault credentials, and unbinds ${
              deleteTarget?.email_address ?? "this account"
            } from future syncs and dispatches.`}
            actionLabel="Confirm Remove"
            cancelLabel="Cancel"
            actionVariant="destructive"
            isActionLoading={deleting}
            onAction={() => void handleDeleteConfirm()}
          />
        </LayoutContent>
      }
    />
  );
}
