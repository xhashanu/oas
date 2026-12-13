import { useCallback, useEffect, useState } from "react";
import {
  ClipboardCopy,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Monitor,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { AlertDialog } from "@astryxdesign/core/AlertDialog";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent, LayoutFooter, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  ListCredentialsResponse,
  PortalCredentialItem,
  RevealedCredentialResponse,
} from "../api/client";
import { formatTime, LoadingState, StatusBadge } from "../components/ui";
import { formatAuthMethodLabel } from "../utils/plainLabels";

const AUTH_METHOD_OPTIONS = [
  { value: "email_otp", label: "Email verification code" },
  { value: "password", label: "Email & password" },
  { value: "magic_link", label: "Email sign-in link" },
  { value: "oauth", label: "Google / social sign-in" },
];

const VERIFICATION_STATUS_OPTIONS = [
  { value: "unverified", label: "Not checked" },
  { value: "manual_verified", label: "Confirmed by you" },
  { value: "live_verified", label: "Verified live" },
  { value: "needs_attention", label: "Needs attention" },
  { value: "suspended", label: "Paused" },
];

export function ProfilesVaultView({
  onNotify,
  onNavigate,
  onOpenLiveBrowser,
  onRefresh,
  initialStatusFilter,
  onClearInitialStatus,
}: {
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onNavigate: (tab: string) => void;
  onOpenLiveBrowser?: (url: string) => void;
  onRefresh?: () => void;
  initialStatusFilter?: string | null;
  onClearInitialStatus?: () => void;
}) {
  const [data, setData] = useState<ListCredentialsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [statusTab, setStatusTab] = useState<string>(initialStatusFilter || "all");
  const [search, setSearch] = useState("");
  const [busyId, setBusyId] = useState<number | null>(null);

  // Ephemeral 15s plaintext secrets revealed by explicit owner action
  const [revealedMap, setRevealedMap] = useState<Record<number, RevealedCredentialResponse>>({});

  // Create / Edit modal state
  const [showForm, setShowForm] = useState(false);
  const [editingItem, setEditingItem] = useState<PortalCredentialItem | null>(null);
  const [saving, setSaving] = useState(false);
  const [formPlatform, setFormPlatform] = useState("");
  const [formDomain, setFormDomain] = useState("");
  const [formPortalUrl, setFormPortalUrl] = useState("");
  const [formLoginUrl, setFormLoginUrl] = useState("");
  const [formProfileUrl, setFormProfileUrl] = useState("");
  const [formAuthMethod, setFormAuthMethod] = useState("email_otp");
  const [formEmail, setFormEmail] = useState("");
  const [formUsername, setFormUsername] = useState("");
  const [formPassword, setFormPassword] = useState("");
  const [formRecoveryNotes, setFormRecoveryNotes] = useState("");
  const [formStatus, setFormStatus] = useState("unverified");
  const [formNotes, setFormNotes] = useState("");

  // Delete confirmation
  const [deleteTarget, setDeleteTarget] = useState<PortalCredentialItem | null>(null);
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    if (initialStatusFilter) {
      setStatusTab(initialStatusFilter);
      onClearInitialStatus?.();
    }
  }, [initialStatusFilter, onClearInitialStatus]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.listCredentials({
        verification_status: statusTab !== "all" ? statusTab : undefined,
        search: search.trim() || undefined,
        limit: 100,
      });
      setData(res);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load saved profiles", "error");
    } finally {
      setLoading(false);
    }
  }, [statusTab, search, onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

  const copyText = async (label: string, value: string | null | undefined) => {
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      onNotify(`${label} copied to clipboard`);
    } catch {
      onNotify(`Could not copy ${label}`, "error");
    }
  };

  const revealSecret = async (cred: PortalCredentialItem, copyField?: "password" | "recovery") => {
    setBusyId(cred.id);
    try {
      const revealed = await api.revealCredential(cred.id);
      setRevealedMap((prev) => ({ ...prev, [cred.id]: revealed }));
      window.setTimeout(() => {
        setRevealedMap((prev) => {
          const next = { ...prev };
          delete next[cred.id];
          return next;
        });
      }, 15000);

      if (copyField === "password") {
        if (revealed.password) {
          await navigator.clipboard.writeText(revealed.password);
          onNotify(`Password copied for ${cred.platform_name} (preview clears in 15s)`);
        } else {
          onNotify("No password stored for this credential (OTP / passwordless)");
        }
      } else if (copyField === "recovery") {
        if (revealed.recovery_notes) {
          await navigator.clipboard.writeText(revealed.recovery_notes);
          onNotify(`Recovery notes copied for ${cred.platform_name} (clears in 15s)`);
        } else {
          onNotify("No recovery notes stored");
        }
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to decrypt credential", "error");
    } finally {
      setBusyId(null);
    }
  };

  const hideSecret = (credId: number) => {
    setRevealedMap((prev) => {
      const next = { ...prev };
      delete next[credId];
      return next;
    });
  };

  const verifyUpdate = async (
    cred: PortalCredentialItem,
    patch: {
      login_verified?: boolean;
      profile_url_verified?: boolean;
      backlink_verified?: boolean;
      run_live_link_check?: boolean;
    }
  ) => {
    setBusyId(cred.id);
    try {
      await api.verifyCredential(cred.id, patch);
      onNotify(
        patch.run_live_link_check
          ? `Live link verification completed for ${cred.platform_name}`
          : `Updated verification flags for ${cred.platform_name}`
      );
      await load();
      onRefresh?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Verification failed", "error");
    } finally {
      setBusyId(null);
    }
  };

  const openCreateModal = () => {
    setEditingItem(null);
    setFormPlatform("");
    setFormDomain("");
    setFormPortalUrl("");
    setFormLoginUrl("");
    setFormProfileUrl("");
    setFormAuthMethod("email_otp");
    setFormEmail("");
    setFormUsername("");
    setFormPassword("");
    setFormRecoveryNotes("");
    setFormStatus("unverified");
    setFormNotes("");
    setShowForm(true);
  };

  const openEditModal = (cred: PortalCredentialItem) => {
    setEditingItem(cred);
    setFormPlatform(cred.platform_name);
    setFormDomain(cred.domain);
    setFormPortalUrl(cred.portal_url);
    setFormLoginUrl(cred.login_url ?? "");
    setFormProfileUrl(cred.profile_url ?? "");
    setFormAuthMethod(cred.auth_method || "email_otp");
    setFormEmail(cred.login_email);
    setFormUsername(cred.username ?? "");
    setFormPassword("");
    setFormRecoveryNotes("");
    setFormStatus(cred.verification_status || "unverified");
    setFormNotes(cred.notes ?? "");
    setShowForm(true);
  };

  const handleSaveForm = async () => {
    if (!formPlatform.trim() || !formPortalUrl.trim() || !formEmail.trim()) {
      onNotify("Platform Name, Portal URL, and Login Email are required", "error");
      return;
    }
    setSaving(true);
    try {
      if (editingItem) {
        await api.updateCredential(editingItem.id, {
          platform_name: formPlatform.trim(),
          portal_url: formPortalUrl.trim(),
          login_url: formLoginUrl.trim() || null,
          profile_url: formProfileUrl.trim() || null,
          auth_method: formAuthMethod,
          login_email: formEmail.trim(),
          username: formUsername.trim() || null,
          password: formPassword ? formPassword : undefined,
          recovery_notes: formRecoveryNotes ? formRecoveryNotes : undefined,
          verification_status: formStatus,
          notes: formNotes.trim() || null,
        });
        onNotify(`Updated credential for ${formPlatform.trim()}`);
      } else {
        await api.createCredential({
          platform_name: formPlatform.trim(),
          domain: formDomain.trim() || undefined,
          portal_url: formPortalUrl.trim(),
          login_url: formLoginUrl.trim() || undefined,
          profile_url: formProfileUrl.trim() || undefined,
          auth_method: formAuthMethod,
          login_email: formEmail.trim(),
          username: formUsername.trim() || undefined,
          password: formPassword || undefined,
          recovery_notes: formRecoveryNotes || undefined,
          notes: formNotes.trim() || undefined,
          verification_status: formStatus,
        });
        onNotify(`Saved new profile ${formPlatform.trim()} to vault`);
      }
      setShowForm(false);
      await load();
      onRefresh?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save credential", "error");
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await api.deleteCredential(deleteTarget.id);
      onNotify(`Removed ${deleteTarget.platform_name} from vault`);
      setDeleteTarget(null);
      await load();
      onRefresh?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Delete failed", "error");
    } finally {
      setDeleting(false);
    }
  };

  const summary = data?.summary;
  const creds = data?.credentials ?? [];

  return (
    <>
      <Layout
        height="auto"
        padding={0}
        header={
          <LayoutHeader hasDivider>
            <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
              <VStack gap={0.5}>
                <Heading level={1}>Saved Logins &amp; Profiles</Heading>
                <Text type="supporting" color="secondary">
                  Accounts, sign-in details, and public profiles used across partner and directory websites
                </Text>
              </VStack>
              <HStack gap={2} align="center" wrap="wrap">
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<Icon icon={RefreshCw} size="xsm" />}
                  label="Refresh"
                  onClick={() => void load()}
                />
                <Button
                  variant="primary"
                  size="sm"
                  icon={<Icon icon={Plus} size="xsm" />}
                  label="Add Saved Login"
                  onClick={openCreateModal}
                />
              </HStack>
            </HStack>
          </LayoutHeader>
        }
        content={
          <LayoutContent padding={0}>
            <VStack gap={4}>
              {/* Summary Metrics */}
              <Grid columns={{ minWidth: 160, max: 5 }} gap={3}>
                <Card padding={4} elevation="low">
                  <VStack gap={0.5}>
                    <Text type="supporting" color="secondary">
                      Total Saved
                    </Text>
                    <Text type="display-2" weight="bold" hasTabularNumbers>
                      {summary?.total ?? 0}
                    </Text>
                  </VStack>
                </Card>
                <Card padding={4} elevation="low">
                  <VStack gap={0.5}>
                    <Text type="supporting" color="secondary">
                      Verified Live
                    </Text>
                    <Text type="display-2" weight="bold" color="primary" hasTabularNumbers>
                      {summary?.live_verified ?? 0}
                    </Text>
                  </VStack>
                </Card>
                <Card padding={4} elevation="low">
                  <VStack gap={0.5}>
                    <Text type="supporting" color="secondary">
                      Confirmed by You
                    </Text>
                    <Text type="display-2" weight="bold" hasTabularNumbers>
                      {summary?.manual_verified ?? 0}
                    </Text>
                  </VStack>
                </Card>
                <Card padding={4} elevation="low">
                  <VStack gap={0.5}>
                    <Text type="supporting" color="secondary">
                      Not Checked
                    </Text>
                    <Text type="display-2" weight="bold" color="accent" hasTabularNumbers>
                      {summary?.unverified ?? 0}
                    </Text>
                  </VStack>
                </Card>
                <Card padding={4} elevation="low">
                  <VStack gap={0.5}>
                    <Text type="supporting" color="secondary">
                      Needs Attention
                    </Text>
                    <Text type="display-2" weight="bold" hasTabularNumbers>
                      {summary?.needs_attention ?? 0}
                    </Text>
                  </VStack>
                </Card>
              </Grid>

              {/* Filter Tabs & Search */}
              <Card padding={4} elevation="low">
                <VStack gap={3}>
                  <HStack justify="between" align="end" gap={3} wrap="wrap">
                    <TextInput
                      label="Search Platform, Domain, Email, or URL"
                      size="sm"
                      value={search}
                      onChange={setSearch}
                      placeholder="futurepedia, dev.to, ops@..."
                      startIcon={<Icon icon={Search} size="xsm" />}
                      hasClear
                    />
                    <Link onClick={() => onNavigate("backlinks?subtab=live_browser")}>
                      Open Guided Live Browser
                    </Link>
                  </HStack>

                  <TabList value={statusTab} onChange={setStatusTab} hasDivider>
                    <Tab value="all" label={`All (${summary?.total ?? 0})`} />
                    <Tab value="unverified" label={`Not Checked (${summary?.unverified ?? 0})`} />
                    <Tab
                      value="manual_verified"
                      label={`Confirmed by You (${summary?.manual_verified ?? 0})`}
                    />
                    <Tab
                      value="live_verified"
                      label={`Verified Live (${summary?.live_verified ?? 0})`}
                    />
                    <Tab
                      value="needs_attention"
                      label={`Needs Attention (${summary?.needs_attention ?? 0})`}
                    />
                    <Tab value="suspended" label={`Paused (${summary?.suspended ?? 0})`} />
                  </TabList>
                </VStack>
              </Card>

              {/* Vault Credential Cards */}
              {loading && !data ? (
                <LoadingState text="Loading saved profiles and credentials vault..." />
              ) : creds.length === 0 ? (
                <EmptyState
                  title="No Saved Profiles Match Filter"
                  description="Signups completed automatically by browser-use or added manually appear here."
                  actions={
                    <Button
                      variant="primary"
                      size="sm"
                      label="Add Manual Profile"
                      onClick={openCreateModal}
                    />
                  }
                />
              ) : (
                <VStack gap={3}>
                  {creds.map((cred) => {
                    const revealed = revealedMap[cred.id];
                    const isBusy = busyId === cred.id;
                    return (
                      <Card key={cred.id} padding={4} elevation="low">
                        <VStack gap={3}>
                          <HStack justify="between" align="center" gap={2} wrap="wrap">
                            <HStack gap={2} align="center" wrap="wrap">
                              <Icon icon={KeyRound} size="sm" />
                              <Heading level={4}>{cred.platform_name}</Heading>
                              <Link
                                onClick={() =>
                                  onNavigate(`domains?domainId=${cred.target_domain_id}`)
                                }
                              >
                                {cred.domain}
                              </Link>
                              <Badge variant="neutral" label={formatAuthMethodLabel(cred.auth_method)} />
                              <StatusBadge status={cred.verification_status} />
                              {cred.verified_rel && (
                                <Badge variant="success" label={cred.verified_rel} />
                              )}
                            </HStack>

                            <HStack gap={1.5} align="center" wrap="wrap">
                              {onOpenLiveBrowser && (
                                <Button
                                  variant="secondary"
                                  size="sm"
                                  icon={<Icon icon={Monitor} size="xsm" />}
                                  label="Live Browser"
                                  onClick={() =>
                                    onOpenLiveBrowser(cred.login_url || cred.portal_url)
                                  }
                                />
                              )}
                              <Button
                                variant="ghost"
                                size="sm"
                                icon={<Icon icon={Pencil} size="xsm" />}
                                label="Edit"
                                onClick={() => openEditModal(cred)}
                              />
                              <Button
                                variant="ghost"
                                size="sm"
                                icon={<Icon icon={Trash2} size="xsm" />}
                                label="Delete"
                                onClick={() => setDeleteTarget(cred)}
                              />
                            </HStack>
                          </HStack>

                          {/* Credential Quick Copy & Links Strip */}
                          <Divider />
                          <VStack gap={2}>
                              <HStack justify="between" align="center" gap={2} wrap="wrap">
                                <HStack gap={3} align="center" wrap="wrap">
                                  <Text type="label">{cred.login_email}</Text>
                                  {cred.username && (
                                    <Text type="supporting" color="secondary">
                                      User: {cred.username}
                                    </Text>
                                  )}
                                  {cred.has_password ? (
                                    <Text type="code">
                                      {revealed?.password ? revealed.password : cred.password_mask || "••••••••"}
                                    </Text>
                                  ) : (
                                    <Text type="supporting" color="secondary">
                                      No password needed ({formatAuthMethodLabel(cred.auth_method)})
                                    </Text>
                                  )}
                                </HStack>

                                <HStack gap={1.5} align="center" wrap="wrap">
                                  <Button
                                    variant="secondary"
                                    size="sm"
                                    icon={<Icon icon={ClipboardCopy} size="xsm" />}
                                    label="Copy Email"
                                    onClick={() => void copyText("Email", cred.login_email)}
                                  />
                                  {cred.username && (
                                    <Button
                                      variant="secondary"
                                      size="sm"
                                      icon={<Icon icon={ClipboardCopy} size="xsm" />}
                                      label="Copy Username"
                                      onClick={() => void copyText("Username", cred.username)}
                                    />
                                  )}
                                  {cred.has_password && (
                                    <>
                                      <Button
                                        variant="secondary"
                                        size="sm"
                                        isLoading={isBusy}
                                        icon={<Icon icon={revealed ? EyeOff : Eye} size="xsm" />}
                                        label={revealed ? "Hide Secret" : "Copy Password"}
                                        onClick={() =>
                                          revealed
                                            ? hideSecret(cred.id)
                                            : void revealSecret(cred, "password")
                                        }
                                      />
                                    </>
                                  )}
                                  {cred.has_recovery_notes && (
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      label="Copy 2FA Notes"
                                      onClick={() => void revealSecret(cred, "recovery")}
                                    />
                                  )}
                                </HStack>
                              </HStack>

                              <HStack gap={3} align="center" wrap="wrap">
                                <Link
                                  href={cred.login_url || cred.portal_url}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                >
                                  <HStack gap={1} align="center">
                                    <Text type="supporting">Open Login</Text>
                                    <Icon icon={ExternalLink} size="xsm" />
                                  </HStack>
                                </Link>
                                {cred.profile_url && (
                                  <>
                                    <Link
                                      href={cred.profile_url}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                    >
                                      <HStack gap={1} align="center">
                                        <Text type="supporting">Open Public Profile</Text>
                                        <Icon icon={ExternalLink} size="xsm" />
                                      </HStack>
                                    </Link>
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      icon={<Icon icon={ClipboardCopy} size="xsm" />}
                                      label="Copy Profile URL"
                                      onClick={() => void copyText("Profile URL", cred.profile_url)}
                                    />
                                  </>
                                )}
                                <Text type="supporting" color="secondary">
                                  Updated {formatTime(cred.updated_at)}
                                </Text>
                              </HStack>
                          </VStack>

                          <Divider />

                          {/* Inline Manual + Automated Verification Checklist */}
                          <HStack justify="between" align="center" gap={3} wrap="wrap">
                            <HStack gap={4} align="center" wrap="wrap">
                              <CheckboxInput
                                label="Login Works"
                                size="sm"
                                value={cred.login_verified}
                                isDisabled={isBusy}
                                onChange={(checked) =>
                                  void verifyUpdate(cred, { login_verified: checked })
                                }
                              />
                              <CheckboxInput
                                label="Public Profile Live"
                                size="sm"
                                value={cred.profile_url_verified}
                                isDisabled={isBusy}
                                onChange={(checked) =>
                                  void verifyUpdate(cred, { profile_url_verified: checked })
                                }
                              />
                              <CheckboxInput
                                label="Backlink Verified"
                                size="sm"
                                value={cred.backlink_verified}
                                isDisabled={isBusy}
                                onChange={(checked) =>
                                  void verifyUpdate(cred, { backlink_verified: checked })
                                }
                              />
                            </HStack>

                            <HStack gap={2} align="center">
                              {cred.last_checked_at && (
                                <Text type="supporting" color="secondary">
                                  Checked {formatTime(cred.last_checked_at)}
                                </Text>
                              )}
                              <Button
                                variant="primary"
                                size="sm"
                                isLoading={isBusy}
                                icon={<Icon icon={ShieldCheck} size="xsm" />}
                                label="Run Live Link Check"
                                onClick={() =>
                                  void verifyUpdate(cred, { run_live_link_check: true })
                                }
                              />
                            </HStack>
                          </HStack>

                          {cred.notes && (
                            <Text type="supporting" color="secondary">
                              Notes: {cred.notes}
                            </Text>
                          )}
                        </VStack>
                      </Card>
                    );
                  })}
                </VStack>
              )}
            </VStack>
          </LayoutContent>
        }
      />

      {/* Add / Edit Credential Modal */}
      <Dialog isOpen={showForm} onOpenChange={setShowForm}>
        <Layout
          height="auto"
          padding={0}
          header={
            <DialogHeader
              title={editingItem ? `Edit Profile — ${editingItem.platform_name}` : "Add Manual Profile"}
              onOpenChange={setShowForm}
              hasDivider
            />
          }
          content={
            <LayoutContent padding={4}>
              <VStack gap={3}>
                <FormLayout>
                  <Grid columns={2} gap={3}>
                    <TextInput
                      label="Platform Name"
                      value={formPlatform}
                      onChange={setFormPlatform}
                      placeholder="Futurepedia"
                      isRequired
                    />
                    <TextInput
                      label="Domain (optional override)"
                      value={formDomain}
                      onChange={setFormDomain}
                      placeholder="futurepedia.io"
                      isDisabled={editingItem !== null}
                    />
                    <TextInput
                      label="Portal / Signup URL"
                      value={formPortalUrl}
                      onChange={setFormPortalUrl}
                      placeholder="https://www.futurepedia.io/submit-tool"
                      isRequired
                    />
                    <TextInput
                      label="Login URL (optional)"
                      value={formLoginUrl}
                      onChange={setFormLoginUrl}
                      placeholder="https://www.futurepedia.io/login"
                    />
                    <TextInput
                      label="Public Profile / Listing URL"
                      value={formProfileUrl}
                      onChange={setFormProfileUrl}
                      placeholder="https://www.futurepedia.io/tool/toolbox24"
                    />
                    <Selector
                      label="Auth Method"
                      options={AUTH_METHOD_OPTIONS}
                      value={formAuthMethod}
                      onChange={(v) => setFormAuthMethod(v || "email_otp")}
                    />
                    <TextInput
                      label="Login Email"
                      value={formEmail}
                      onChange={setFormEmail}
                      placeholder="ops@toolbox24.org"
                      isRequired
                    />
                    <TextInput
                      label="Username (optional)"
                      value={formUsername}
                      onChange={setFormUsername}
                      placeholder="toolbox24"
                    />
                    <TextInput
                      label={
                        editingItem
                          ? "Replace Password (leave blank to keep existing)"
                          : "Password (encrypted; leave blank for OTP)"
                      }
                      type="password"
                      value={formPassword}
                      onChange={setFormPassword}
                    />
                    <Selector
                      label="Verification Status"
                      options={VERIFICATION_STATUS_OPTIONS}
                      value={formStatus}
                      onChange={(v) => setFormStatus(v || "unverified")}
                    />
                  </Grid>
                </FormLayout>
                <TextArea
                  label="Recovery / 2FA Backup Notes (encrypted)"
                  value={formRecoveryNotes}
                  onChange={setFormRecoveryNotes}
                  rows={2}
                />
                <TextArea
                  label="Profile Notes (public listing status, pricing tier, etc.)"
                  value={formNotes}
                  onChange={setFormNotes}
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
                  onClick={() => setShowForm(false)}
                />
                <Button
                  variant="primary"
                  size="sm"
                  isLoading={saving}
                  label={editingItem ? "Save Changes" : "Save to Vault"}
                  onClick={() => void handleSaveForm()}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      {/* Delete AlertDialog */}
      <AlertDialog
        isOpen={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null);
        }}
        title={deleteTarget ? `Delete ${deleteTarget.platform_name}?` : "Delete Credential?"}
        description="This permanently deletes the encrypted credential from the vault. The target domain and backlink action records are preserved."
        actionLabel="Delete Profile"
        cancelLabel="Cancel"
        actionVariant="destructive"
        isActionLoading={deleting}
        onAction={() => void handleDelete()}
      />
    </>
  );
}
