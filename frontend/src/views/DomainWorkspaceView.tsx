import { useCallback, useEffect, useState } from "react";
import {
  Ban,
  ChevronLeft,
  ChevronRight,
  ClipboardCopy,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Mail,
  Monitor,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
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
import { Layout, LayoutContent, LayoutFooter, LayoutPanel } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Switch } from "@astryxdesign/core/Switch";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  BacklinkActionItem,
  Domain360Response,
  NextBestPlay,
  PortalCredentialItem,
} from "../api/client";
import { ActionPayloadInspector } from "../components/ActionPayloadInspector";
import { Sheet } from "../components/Sheet";
import {
  formatAuthStateLabel,
  formatTime,
  LoadingState,
  normalizeExternalHttpUrl,
  StatusBadge,
} from "../components/ui";
import {
  formatActionTypeLabel,
  formatFunnelLabel,
  formatHumanReasonLabel,
} from "../utils/plainLabels";

export interface OpenDomainTab {
  id: number;
  domain: string;
  auth_state?: string;
}

const AUTH_CLASSIFICATION_OPTIONS = [
  { value: "logged_in", label: "Signed in (run automatically)" },
  { value: "public_supported", label: "Open form — no login needed" },
  { value: "login_required", label: "Needs sign-in (ask me first)" },
  { value: "unclassified", label: "Not checked yet (ask me first)" },
];

const OMIT_REASON_OPTIONS = [
  { value: "ip_blocked", label: "Site blocked automated visits" },
  { value: "discarded", label: "Low quality or off-topic site" },
  { value: "broken_site", label: "Website is dead or broken" },
  { value: "manual", label: "Skipped manually" },
];

const SITE_TYPE_OPTIONS = [
  { value: "website", label: "Website" },
  { value: "directory", label: "Directory" },
  { value: "edu", label: "University / .edu" },
  { value: "blog", label: "Tech Blog" },
  { value: "github", label: "GitHub Org" },
  { value: "media", label: "Media / PR" },
  { value: "saas", label: "SaaS" },
];

const DOMAIN_STATUS_OPTIONS = [
  { value: "discovered", label: "Discovered" },
  { value: "active", label: "Active (In Progress)" },
  { value: "engaged", label: "Engaged" },
  { value: "won", label: "Link Won" },
  { value: "suppressed", label: "Suppressed" },
];

function dotVariantForAuth(authState?: string): "success" | "warning" | "error" | "neutral" {
  switch ((authState || "").toLowerCase()) {
    case "logged_in":
      return "success";
    case "public_supported":
      return "warning";
    case "login_required":
      return "warning";
    case "blocked":
      return "error";
    default:
      return "neutral";
  }
}

export function DomainWorkspaceView({
  domainId,
  focusProspectId,
  openTabs,
  onSelectTabDomain,
  onCloseTabDomain,
  onBackToDirectory,
  onDomainUpdated,
  onDomainSyncTabMeta,
  onNavigate,
  onOpenSeoAudit,
  onOpenLiveBrowser,
  onOpenMailboxCompose,
  onNotify,
}: {
  domainId: number;
  focusProspectId?: number | null;
  openTabs: OpenDomainTab[];
  onSelectTabDomain: (id: number) => void;
  onCloseTabDomain: (id: number) => void;
  onBackToDirectory: () => void;
  onDomainUpdated: () => void;
  onDomainSyncTabMeta: (tab: OpenDomainTab) => void;
  onNavigate: (tab: string) => void;
  onOpenSeoAudit?: (url: string) => void;
  onOpenLiveBrowser: (url: string, actionId?: number) => void;
  onOpenMailboxCompose?: (email: string) => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [data, setData] = useState<Domain360Response | null>(null);
  const [loading, setLoading] = useState(true);
  const [verifyingLinks, setVerifyingLinks] = useState(false);
  const [savingAuth, setSavingAuth] = useState(false);
  const [showMetaEditor, setShowMetaEditor] = useState(false);
  const [busyActionId, setBusyActionId] = useState<number | null>(null);
  const [inspectedAction, setInspectedAction] = useState<BacklinkActionItem | null>(null);
  const [payloadDraft, setPayloadDraft] = useState("{}");
  const [savingPayload, setSavingPayload] = useState(false);
  const [regeneratingPayload, setRegeneratingPayload] = useState(false);

  // Omit & Discard confirmation modal
  const [showOmitDialog, setShowOmitDialog] = useState(false);
  const [omitReason, setOmitReason] = useState("ip_blocked");
  const [omitNotes, setOmitNotes] = useState("");
  const [omitting, setOmitting] = useState(false);
  const [restoring, setRestoring] = useState(false);

  // Metadata editing fields (tucked in secondary section)
  const [statusEdit, setStatusEdit] = useState("discovered");
  const [siteTypeEdit, setSiteTypeEdit] = useState("website");
  const [priorityEdit, setPriorityEdit] = useState(50);
  const [tagsEdit, setTagsEdit] = useState("");
  const [notesEdit, setNotesEdit] = useState("");
  const [reminderEdit, setReminderEdit] = useState("");
  const [savingMeta, setSavingMeta] = useState(false);

  // Add contact inline form
  const [showAddContact, setShowAddContact] = useState(false);
  const [newContactEmail, setNewContactEmail] = useState("");
  const [newContactName, setNewContactName] = useState("");
  const [addingContact, setAddingContact] = useState(false);

  // Add credential inline form
  const [showAddCred, setShowAddCred] = useState(false);
  const [credPlatform, setCredPlatform] = useState("");
  const [credPortalUrl, setCredPortalUrl] = useState("");
  const [credLoginUrl, setCredLoginUrl] = useState("");
  const [credProfileUrl, setCredProfileUrl] = useState("");
  const [credEmail, setCredEmail] = useState("");
  const [credUsername, setCredUsername] = useState("");
  const [credPassword, setCredPassword] = useState("");
  const [savingCred, setSavingCred] = useState(false);

  // Revealed secret per credential id (auto-clears after 15s)
  const [revealed, setRevealed] = useState<Record<number, string>>({});

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.getDomain360(domainId);
      setData(res);
      setStatusEdit(res.domain.status);
      setSiteTypeEdit(res.domain.site_type);
      setPriorityEdit(res.domain.priority_score ?? 50);
      setTagsEdit((res.domain.tags ?? []).join(", "));
      setNotesEdit(res.domain.notes ?? "");
      setReminderEdit(res.domain.reminder_at ? res.domain.reminder_at.slice(0, 10) : "");
      setCredPlatform(res.domain.display_name || res.domain.domain);
      setCredPortalUrl(`https://${res.domain.domain}`);
      onDomainSyncTabMeta({
        id: res.domain.id,
        domain: res.domain.domain,
        auth_state: res.domain.auth_state,
      });
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load Domain Workspace", "error");
    } finally {
      setLoading(false);
    }
  }, [domainId, onDomainSyncTabMeta, onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleClassifyUpdate = async (
    nextAuthState?: string,
    nextAutoRun?: boolean
  ) => {
    if (!data) return;
    setSavingAuth(true);
    try {
      const updated = await api.classifyDomain(data.domain.id, {
        auth_state: nextAuthState,
        auto_run_supported: nextAutoRun,
      });
      onNotify(
        `Updated ${updated.domain}: ${formatAuthStateLabel(updated.auth_state)} · Auto-run ${
          updated.auto_run_supported ? "ON" : "OFF"
        }`
      );
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Classification update failed", "error");
    } finally {
      setSavingAuth(false);
    }
  };

  const handleOmitDomain = async () => {
    if (!data) return;
    setOmitting(true);
    try {
      const res = await api.omitDomain(data.domain.id, {
        reason: omitReason,
        notes: omitNotes.trim() || undefined,
      });
      onNotify(
        `Omitted ${res.domain.domain} (${omitReason}) — rejected ${res.rejected_actions} action(s), cancelled ${res.cancelled_jobs} job(s), closed ${res.closed_tabs.length} browser tab(s)`
      );
      setShowOmitDialog(false);
      setOmitNotes("");
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to omit domain", "error");
    } finally {
      setOmitting(false);
    }
  };

  const handleRestoreDomain = async () => {
    if (!data) return;
    setRestoring(true);
    try {
      const res = await api.restoreDomain(data.domain.id);
      onNotify(`Restored ${res.domain.domain} to Unclassified (Queue)`);
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Restore failed", "error");
    } finally {
      setRestoring(false);
    }
  };

  const handleSaveMeta = async () => {
    if (!data) return;
    setSavingMeta(true);
    try {
      const tags = tagsEdit
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean);
      await api.updateDomain(data.domain.id, {
        status: statusEdit,
        site_type: siteTypeEdit,
        priority_score: priorityEdit,
        tags,
        notes: notesEdit || null,
        reminder_at: reminderEdit ? `${reminderEdit}T09:00:00Z` : null,
      });
      onNotify(`Saved metadata for ${data.domain.domain}`);
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to update domain", "error");
    } finally {
      setSavingMeta(false);
    }
  };

  const handleVerifyDomainLinks = async () => {
    if (!data) return;
    setVerifyingLinks(true);
    try {
      await api.verifyDomainLinks(data.domain.id);
      onNotify(`Live link verification finished for ${data.domain.domain}`);
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Link check failed", "error");
    } finally {
      setVerifyingLinks(false);
    }
  };

  const handleInspectAction = async (actionId: number) => {
    setBusyActionId(actionId);
    try {
      const fresh = await api.getBacklinkAction(actionId);
      setInspectedAction(fresh);
      setPayloadDraft(JSON.stringify(fresh.payload ?? {}, null, 2));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load action payload", "error");
    } finally {
      setBusyActionId(null);
    }
  };

  const handleSavePayload = async (parsedPayload: Record<string, unknown>) => {
    if (!inspectedAction) return;
    setSavingPayload(true);
    try {
      const updated = await api.updateBacklinkActionPayload(inspectedAction.id, parsedPayload);
      setInspectedAction(updated);
      setPayloadDraft(JSON.stringify(updated.payload ?? {}, null, 2));
      onNotify(`Saved v2 payload for action #${updated.id}`);
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save payload", "error");
    } finally {
      setSavingPayload(false);
    }
  };

  const handleRegeneratePayload = async (siteType?: string) => {
    if (!inspectedAction) return;
    setRegeneratingPayload(true);
    try {
      const updated = await api.refreshBacklinkActionPayload(inspectedAction.id, {
        regenerate: true,
        site_type: siteType || undefined,
      });
      setInspectedAction(updated);
      setPayloadDraft(JSON.stringify(updated.payload ?? {}, null, 2));
      onNotify(`Generated fresh v2 payload for action #${updated.id}`);
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to regenerate payload", "error");
    } finally {
      setRegeneratingPayload(false);
    }
  };

  const handleStartOverAction = async (actionId: number, clearSession = false) => {
    setBusyActionId(actionId);
    try {
      const res = await api.startOverBacklinkAction(actionId, {
        target_status: "pending_approval",
        regenerate_payload: true,
        clear_domain_session: clearSession,
        enqueue_execution: false,
      });
      if (inspectedAction?.id === actionId) {
        setInspectedAction(res.action);
        setPayloadDraft(JSON.stringify(res.action.payload ?? {}, null, 2));
      }
      onNotify(
        `Reset action #${actionId} (${res.previous_status} -> pending_approval) with fresh v2 payload` +
          (clearSession ? " and cleared domain session" : "")
      );
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Start over failed", "error");
    } finally {
      setBusyActionId(null);
    }
  };

  const handlePlayAction = async (play: NextBestPlay) => {
    if (!data) return;
    try {
      if (
        (play.action_type === "create_draft" || play.action_type === "generate_draft") &&
        play.payload?.prospect_id
      ) {
        const draft = await api.createDraft({
          prospect_id: Number(play.payload.prospect_id),
        });
        onNotify(`Draft #${draft.id} created for review`);
        await load();
        onDomainUpdated();
        return;
      }
      if (play.action_type === "verify_domain_links" || play.action_type === "verify_live_links") {
        await handleVerifyDomainLinks();
        return;
      }
      if (play.action_type === "verify_credential" || play.action_type === "verify_profile") {
        const credId = Number(play.payload?.credential_id || 0);
        if (credId > 0) {
          await api.verifyCredential(credId, { run_live_link_check: true });
          onNotify("Profile live check completed");
          await load();
          onDomainUpdated();
        }
        return;
      }
      if (play.action_type === "approve_and_execute_action" && play.payload?.action_id) {
        const actionId = Number(play.payload.action_id);
        await api.approveBacklinkAction(actionId, { enqueue_execution: true });
        onNotify(`Action #${actionId} approved & queued`);
        await load();
        onDomainUpdated();
        return;
      }
      if (
        play.action_type === "prepare_directory" ||
        play.action_type === "create_contact_form" ||
        play.action_type === "launch_funnel"
      ) {
        const res = await api.discoverBacklinkFunnel({
          funnel: play.funnel,
          seed_topic: data.domain.domain,
          limit: 3,
        });
        onNotify(`Queued ${res.created} opportunity(ies) in ${play.funnel}`);
        await load();
        onDomainUpdated();
        return;
      }
      onNavigate("backlinks");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to execute play", "error");
    }
  };

  const handleRevealPassword = async (cred: PortalCredentialItem, copyToClipboard = false) => {
    try {
      const res = await api.revealCredential(cred.id);
      if (res.password) {
        setRevealed((prev) => ({ ...prev, [cred.id]: res.password }));
        window.setTimeout(() => {
          setRevealed((prev) => {
            const copy = { ...prev };
            delete copy[cred.id];
            return copy;
          });
        }, 15000);
        if (copyToClipboard) {
          await navigator.clipboard.writeText(res.password);
          onNotify(`Password copied for ${cred.platform_name} (clears preview in 15s)`);
        }
      } else {
        onNotify("No password stored (passwordless / OTP login)");
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to reveal password", "error");
    }
  };

  const handleCopyText = async (label: string, val: string | null | undefined) => {
    if (!val) return;
    try {
      await navigator.clipboard.writeText(val);
      onNotify(`${label} copied`);
    } catch {
      onNotify(`Copy failed for ${label}`, "error");
    }
  };

  const handleVerifyCredToggle = async (
    cred: PortalCredentialItem,
    patch: {
      login_verified?: boolean;
      profile_url_verified?: boolean;
      backlink_verified?: boolean;
      run_live_link_check?: boolean;
    }
  ) => {
    try {
      await api.verifyCredential(cred.id, patch);
      onNotify(`Verification updated for ${cred.platform_name}`);
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Verification update failed", "error");
    }
  };

  const handleAddContact = async () => {
    if (!data || !newContactEmail.trim()) return;
    setAddingContact(true);
    try {
      await api.createProspect({
        target_url: `https://${data.domain.domain}`,
        contact_email: newContactEmail.trim(),
        contact_name: newContactName.trim() || null,
        discovery_mode: "manual",
      });
      onNotify(`Added contact ${newContactEmail.trim()}`);
      setNewContactEmail("");
      setNewContactName("");
      setShowAddContact(false);
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to add contact", "error");
    } finally {
      setAddingContact(false);
    }
  };

  const handleAddCredential = async () => {
    if (!data || !credEmail.trim() || !credPortalUrl.trim()) return;
    setSavingCred(true);
    try {
      await api.createCredential({
        domain: data.domain.domain,
        platform_name: credPlatform.trim() || data.domain.domain,
        portal_url: credPortalUrl.trim(),
        login_url: credLoginUrl.trim() || undefined,
        profile_url: credProfileUrl.trim() || undefined,
        login_email: credEmail.trim(),
        username: credUsername.trim() || undefined,
        password: credPassword || undefined,
        auth_method: credPassword ? "password" : "email_otp",
      });
      onNotify(`Saved credential for ${credPlatform || data.domain.domain}`);
      setCredPassword("");
      setShowAddCred(false);
      await load();
      onDomainUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save credential", "error");
    } finally {
      setSavingCred(false);
    }
  };

  const currentTabIndex = openTabs.findIndex((t) => t.id === domainId);
  const prevTab = currentTabIndex > 0 ? openTabs[currentTabIndex - 1] : null;
  const nextTab =
    currentTabIndex >= 0 && currentTabIndex + 1 < openTabs.length
      ? openTabs[currentTabIndex + 1]
      : null;

  const domain = data?.domain;
  const safeHomeUrl = normalizeExternalHttpUrl(domain ? `https://${domain.domain}` : null);
  const activeSession = data?.browser_sessions?.[0];
  const isBlocked = domain?.auth_state === "blocked" || domain?.status === "suppressed";

  const oppProspects = (data?.opportunities ?? []).filter((o) => o.kind !== "backlink_action");
  const oppActions = (data?.opportunities ?? []).filter((o) => o.kind === "backlink_action");

  return (
    <>
      <Layout height="auto" padding={0}>
        <VStack gap={4}>
          {/* Multi-Prospect Tab Strip */}
          <Section padding={2} variant="section">
            <HStack justify="between" align="center" gap={2} wrap="wrap">
              <TabList
                value={String(domainId)}
                overflow="auto"
                onChange={(val) => {
                  if (val === "__all__") {
                    onBackToDirectory();
                    return;
                  }
                  const nextId = Number(val);
                  if (Number.isFinite(nextId)) onSelectTabDomain(nextId);
                }}
              >
                <Tab
                  value="__all__"
                  label="All Prospects"
                  icon={<Icon icon={ChevronLeft} size="xsm" />}
                />
                {openTabs.map((t) => (
                  <Tab
                    key={t.id}
                    value={String(t.id)}
                    label={t.domain}
                    icon={<StatusDot variant={dotVariantForAuth(t.auth_state)} label={t.auth_state || "unclassified"} />}
                  />
                ))}
              </TabList>

              <HStack gap={1.5} align="center">
                {prevTab && (
                  <Button
                    variant="ghost"
                    size="sm"
                    icon={<Icon icon={ChevronLeft} size="xsm" />}
                    label="Prev"
                    onClick={() => onSelectTabDomain(prevTab.id)}
                  />
                )}
                {nextTab && (
                  <Button
                    variant="ghost"
                    size="sm"
                    endContent={<Icon icon={ChevronRight} size="xsm" />}
                    label="Next"
                    onClick={() => onSelectTabDomain(nextTab.id)}
                  />
                )}
                {openTabs.some((t) => t.id === domainId) && (
                  <Button
                    variant="ghost"
                    size="sm"
                    icon={<Icon icon={X} size="xsm" />}
                    label="Close Tab"
                    onClick={() => onCloseTabDomain(domainId)}
                  />
                )}
              </HStack>
            </HStack>
          </Section>

          {loading && !data ? (
            <LoadingState text="Loading large prospect & domain workspace..." />
          ) : !data || !domain ? (
            <EmptyState
              title="Domain Not Found"
              description="This prospect domain could not be loaded or was removed."
              actions={
                <Button variant="primary" size="sm" label="Back to Domains" onClick={onBackToDirectory} />
              }
            />
          ) : (
            <VStack gap={4}>
              {/* Blocked / Omitted Recovery Banner */}
              {isBlocked && (
                <Banner
                  status="error"
                  container="card"
                  title={`Domain Omitted / Blocked (${domain.blocked_reason || "suppressed"})`}
                  description="All pending outreach drafts, backlink queue items, and automation runs are disabled and blocked for this domain."
                  endContent={
                    <Button
                      variant="secondary"
                      size="sm"
                      isLoading={restoring}
                      icon={<Icon icon={RotateCcw} size="xsm" />}
                      label="Restore Domain"
                      onClick={() => void handleRestoreDomain()}
                    />
                  }
                />
              )}

              {/* Front Hero & Operational Action Bar */}
              <Section padding={5} variant="section">
                <VStack gap={4}>
                  <HStack justify="between" align="start" gap={3} wrap="wrap">
                    <VStack gap={1.5}>
                      <HStack gap={2} align="center" wrap="wrap">
                        <Heading level={1}>{domain.domain}</Heading>
                        <Badge
                          variant={
                            domain.auth_state === "logged_in"
                              ? "success"
                              : domain.auth_state === "public_supported"
                                ? "info"
                                : domain.auth_state === "blocked"
                                  ? "error"
                                  : "warning"
                          }
                          label={formatAuthStateLabel(domain.auth_state)}
                        />
                        <StatusBadge status={domain.status} />
                        <Badge variant="neutral" label={domain.site_type} />
                        <Badge variant="info" label={`Priority ${domain.priority_score}`} />
                      </HStack>
                      <HStack gap={2} align="center" wrap="wrap">
                        {domain.display_name && domain.display_name !== domain.domain && (
                          <Text type="supporting" color="secondary">
                            {domain.display_name}
                          </Text>
                        )}
                        {activeSession ? (
                          <Badge
                            variant={activeSession.logged_in_confirmed ? "success" : "neutral"}
                            label={
                              activeSession.hours_remaining !== null
                                ? `Browser Session Active (${activeSession.hours_remaining}h remaining)`
                                : "Browser Session Saved"
                            }
                          />
                        ) : (
                          <Badge variant="neutral" label="No Confirmed Browser Session" />
                        )}
                        {domain.email_intel?.learned_pattern && (
                          <Badge variant="info" label={`Pattern: ${domain.email_intel.learned_pattern}`} />
                        )}
                      </HStack>
                    </VStack>

                    <HStack gap={2} align="center" wrap="wrap">
                      {safeHomeUrl && (
                        <Link href={safeHomeUrl} isExternalLink target="_blank" rel="noopener noreferrer">
                          <HStack gap={1} align="center">
                            <Icon icon={ExternalLink} size="xsm" />
                            <Text type="label">Open External URL</Text>
                          </HStack>
                        </Link>
                      )}
                      <Button
                        variant="secondary"
                        size="sm"
                        icon={<Icon icon={Monitor} size="xsm" />}
                        label="Open Guided Browser"
                        onClick={() => onOpenLiveBrowser(`https://${domain.domain}`)}
                      />
                      <Button
                        variant="secondary"
                        size="sm"
                        isLoading={verifyingLinks}
                        icon={<Icon icon={RefreshCw} size="xsm" />}
                        label="Check Live Links"
                        onClick={() => void handleVerifyDomainLinks()}
                      />
                      {!isBlocked && (
                        <Button
                          variant="destructive"
                          size="sm"
                          icon={<Icon icon={Ban} size="xsm" />}
                          label="Block / Skip Website"
                          onClick={() => setShowOmitDialog(true)}
                        />
                      )}
                    </HStack>
                  </HStack>

                  {/* Site Auth Classification & Auto-Run Control Bar */}
                  <Divider />
                  <Grid columns={{ minWidth: 220, max: 3 }} gap={3} align="center">
                    <Selector
                      label="How should the assistant treat this website?"
                      size="sm"
                      isDisabled={savingAuth || isBlocked}
                      options={AUTH_CLASSIFICATION_OPTIONS}
                      value={
                        isBlocked ? "unclassified" : domain.auth_state || "unclassified"
                      }
                      onChange={(val) => {
                        if (!val) return;
                        const defaultAuto = val === "logged_in" || val === "public_supported";
                        void handleClassifyUpdate(val, defaultAuto);
                      }}
                    />
                    <Switch
                      label="Allow automatic runs (skip manual approval queue)"
                      value={Boolean(domain.auto_run_supported) && !isBlocked}
                      isDisabled={savingAuth || isBlocked}
                      onChange={(checked) => void handleClassifyUpdate(undefined, checked)}
                    />
                    <HStack justify="end" gap={2}>
                      {!activeSession?.logged_in_confirmed && !isBlocked && (
                        <Button
                          variant="primary"
                          size="sm"
                          icon={<Icon icon={KeyRound} size="xsm" />}
                          label="Log In & Capture Session"
                          onClick={() => onOpenLiveBrowser(`https://${domain.domain}`)}
                        />
                      )}
                    </HStack>
                  </Grid>

                  {/* Key System Metrics Front Strip */}
                  <MetadataList columns="multi" orientation="horizontal">
                    <MetadataListItem label="Target Pages">{oppProspects.length}</MetadataListItem>
                    <MetadataListItem label="Funnel Actions">{oppActions.length}</MetadataListItem>
                    <MetadataListItem label="Known Contacts">{data.contacts.length}</MetadataListItem>
                    <MetadataListItem label="Drafts">{data.drafts.length}</MetadataListItem>
                    <MetadataListItem label="Live Links">
                      {domain.links_live_count} ({domain.dofollow_count} dofollow)
                    </MetadataListItem>
                    <MetadataListItem label="MX Provider">
                      {domain.mx_provider || domain.email_intel?.mx_provider || "Unknown"}
                    </MetadataListItem>
                  </MetadataList>
                </VStack>
              </Section>

              {/* Two-Column Full-Width Workspace Body */}
              <Layout
                height="auto"
                padding={0}
                content={
                  <VStack gap={4}>
                    {/* 1. Next Best Plays (Up Front) */}
                    <Section padding={4} variant="section">
                      <VStack gap={3}>
                        <HStack justify="between" align="center">
                          <HStack gap={1.5} align="center">
                            <Icon icon={Sparkles} size="sm" />
                            <Heading level={3}>Next Best Plays & Operational Actions</Heading>
                          </HStack>
                          <Badge variant="info" label={`${data.next_plays.length} ready`} />
                        </HStack>
                        {data.next_plays.length === 0 ? (
                          <Text type="supporting" color="secondary">
                            No immediate next plays pending on {domain.domain}. Use opportunities below or add a new contact/action.
                          </Text>
                        ) : (
                          <Grid columns={{ minWidth: 280, max: 2 }} gap={3}>
                            {data.next_plays.map((play) => (
                              <Card key={play.id} padding={3} elevation="low">
                                <VStack gap={2}>
                                  <HStack justify="between" align="center">
                                    <HStack gap={1.5} align="center">
                                      <Badge variant="info" label={`Priority ${play.priority}`} />
                                      <Badge variant="neutral" label={formatFunnelLabel(play.funnel)} />
                                    </HStack>
                                  </HStack>
                                  <Text type="label">{play.title}</Text>
                                  <Text type="supporting" color="secondary">
                                    {play.reason}
                                  </Text>
                                  <HStack justify="end">
                                    <Button
                                      variant="primary"
                                      size="sm"
                                      isDisabled={isBlocked}
                                      label="Run Now"
                                      onClick={() => void handlePlayAction(play)}
                                    />
                                  </HStack>
                                </VStack>
                              </Card>
                            ))}
                          </Grid>
                        )}
                      </VStack>
                    </Section>

                    {/* 2. Target Pages / Prospects (Email & Broken Link Opportunities) */}
                    <Section padding={4} variant="section">
                      <VStack gap={3}>
                        <HStack justify="between" align="center" wrap="wrap" gap={2}>
                          <Heading level={3}>
                            Target Prospect Pages & Opportunities ({oppProspects.length})
                          </Heading>
                          <Button
                            variant="secondary"
                            size="sm"
                            icon={<Icon icon={Plus} size="xsm" />}
                            label="Add Contact / Page"
                            onClick={() => setShowAddContact(true)}
                          />
                        </HStack>

                        {oppProspects.length === 0 ? (
                          <EmptyState
                            title="No Outreach Pages Yet"
                            description="Run discovery queries or add a manual prospect page/contact in the rail."
                            isCompact
                          />
                        ) : (
                          <VStack gap={2}>
                            {oppProspects.map((opp) => {
                              const targetHref = normalizeExternalHttpUrl(opp.target_url);
                              const brokenHref = normalizeExternalHttpUrl(opp.broken_url);
                              const isFocused = focusProspectId != null && opp.id === focusProspectId;
                              return (
                                <Card key={`p-${opp.id}`} padding={4} elevation="low">
                                  <VStack gap={2}>
                                    <HStack justify="between" align="center" wrap="wrap" gap={2}>
                                      <HStack gap={1.5} align="center" wrap="wrap">
                                        <Badge variant="info" label={opp.funnel || "prospect"} />
                                        <StatusBadge status={opp.status} />
                                        {opp.email_verification_status && (
                                          <StatusBadge status={opp.email_verification_status} />
                                        )}
                                        {isFocused && <Badge variant="success" label="Focused Prospect" />}
                                      </HStack>
                                      {targetHref && (
                                        <Link
                                          href={targetHref}
                                          isExternalLink
                                          target="_blank"
                                          rel="noopener noreferrer"
                                        >
                                          Open Page
                                        </Link>
                                      )}
                                    </HStack>

                                    <Text type="label">{opp.target_url}</Text>
                                    {brokenHref && (
                                      <Text type="supporting" color="secondary">
                                        Broken ref:{" "}
                                        <Link
                                          href={brokenHref}
                                          isExternalLink
                                          target="_blank"
                                          rel="noopener noreferrer"
                                        >
                                          {opp.broken_url}
                                        </Link>
                                      </Text>
                                    )}
                                    {opp.contact_email && (
                                      <Text type="supporting">Contact: {opp.contact_email}</Text>
                                    )}

                                    <HStack gap={2} align="center" wrap="wrap">
                                      <Button
                                        variant="secondary"
                                        size="sm"
                                        isDisabled={isBlocked}
                                        icon={<Icon icon={ShieldCheck} size="xsm" />}
                                        label="Verify Contact"
                                        onClick={async () => {
                                          try {
                                            await api.verifyProspect(opp.id, true);
                                            onNotify(`Verified contact for prospect #${opp.id}`);
                                            await load();
                                            onDomainUpdated();
                                          } catch (err) {
                                            onNotify(
                                              err instanceof Error ? err.message : "Verify failed",
                                              "error"
                                            );
                                          }
                                        }}
                                      />
                                      <Button
                                        variant="primary"
                                        size="sm"
                                        isDisabled={isBlocked}
                                        icon={<Icon icon={Mail} size="xsm" />}
                                        label="Generate Draft"
                                        onClick={async () => {
                                          try {
                                            const draft = await api.createDraft({ prospect_id: opp.id });
                                            onNotify(`Created Draft #${draft.id}`);
                                            await load();
                                            onDomainUpdated();
                                          } catch (err) {
                                            onNotify(
                                              err instanceof Error ? err.message : "Draft creation failed",
                                              "error"
                                            );
                                          }
                                        }}
                                      />
                                      {onOpenSeoAudit && (
                                        <Button
                                          variant="ghost"
                                          size="sm"
                                          label="SEO Audit"
                                          onClick={() => onOpenSeoAudit(opp.target_url)}
                                        />
                                      )}
                                    </HStack>
                                  </VStack>
                                </Card>
                              );
                            })}
                          </VStack>
                        )}
                      </VStack>
                    </Section>

                    {/* 3. Backlink Funnel Actions & Automation Queue */}
                    <Section padding={4} variant="section">
                      <VStack gap={3}>
                        <HStack justify="between" align="center" wrap="wrap" gap={2}>
                          <Heading level={3}>
                            Backlink Funnel Actions & Queue ({oppActions.length})
                          </Heading>
                          <Button
                            variant="secondary"
                            size="sm"
                            label="Open Backlink Studio"
                            onClick={() => onNavigate("backlinks")}
                          />
                        </HStack>

                        {oppActions.length === 0 ? (
                          <EmptyState
                            title="No Backlink Actions Queued"
                            description="Discover or prepare directory, profile, or citation actions for this domain."
                            isCompact
                          />
                        ) : (
                          <VStack gap={2}>
                            {oppActions.map((act) => {
                              const actHref = normalizeExternalHttpUrl(act.result_url || act.target_url);
                              const pausedHref = normalizeExternalHttpUrl(act.last_paused_url);
                              const autoEligible =
                                !isBlocked &&
                                Boolean(domain.auto_run_supported) &&
                                (domain.auth_state === "logged_in" ||
                                  domain.auth_state === "public_supported");
                              return (
                                <Card key={`a-${act.id}`} padding={4} elevation="low">
                                  <VStack gap={2}>
                                    <HStack justify="between" align="center" wrap="wrap" gap={2}>
                                      <HStack gap={1.5} align="center" wrap="wrap">
                                        <Badge variant="info" label={formatFunnelLabel(act.funnel)} />
                                        {act.action_type && (
                                          <Badge variant="neutral" label={formatActionTypeLabel(act.action_type)} />
                                        )}
                                        <StatusBadge status={act.status} />
                                        {act.rel_attribute && <StatusBadge status={act.rel_attribute} />}
                                        <Badge
                                          variant={autoEligible ? "success" : "warning"}
                                          label={
                                            autoEligible
                                              ? "Ready automatically"
                                              : "Waiting for your review"
                                          }
                                        />
                                      </HStack>
                                      {actHref && (
                                        <Link
                                          href={actHref}
                                          isExternalLink
                                          target="_blank"
                                          rel="noopener noreferrer"
                                        >
                                          Open Target
                                        </Link>
                                      )}
                                    </HStack>

                                    <Text type="label">{act.target_url}</Text>
                                    {pausedHref && (
                                      <Text type="supporting" color="secondary">
                                        Last paused URL: {act.last_paused_url}
                                      </Text>
                                    )}
                                    {act.needs_human_reason && (
                                      <Banner
                                        status="warning"
                                        title={`Needs Your Help: ${formatHumanReasonLabel(act.needs_human_reason)}`}
                                        description="Open the guided live browser to finish signing in or complete the check, then let OAS resume."
                                        endContent={
                                          <Button
                                            variant="primary"
                                            size="sm"
                                            label="Open Guided Help"
                                            onClick={() =>
                                              onOpenLiveBrowser(
                                                act.last_paused_url || act.target_url,
                                                act.id
                                              )
                                            }
                                          />
                                        }
                                      />
                                    )}

                                    <HStack gap={2} align="center" wrap="wrap">
                                      <Button
                                        variant="secondary"
                                        size="sm"
                                        isLoading={busyActionId === act.id}
                                        label="Inspect Payload"
                                        onClick={() => void handleInspectAction(act.id)}
                                      />
                                      <Button
                                        variant="secondary"
                                        size="sm"
                                        isLoading={busyActionId === act.id}
                                        icon={<Icon icon={RotateCcw} size="xsm" />}
                                        label="Start Over"
                                        onClick={() => void handleStartOverAction(act.id, false)}
                                      />
                                      {(act.action_type === "browser_form" ||
                                        act.action_type === "directory_submit" ||
                                        act.action_type === "profile_create") &&
                                        !isBlocked && (
                                          <Button
                                            variant="secondary"
                                            size="sm"
                                            isLoading={busyActionId === act.id}
                                            label="Preview"
                                            onClick={async () => {
                                              setBusyActionId(act.id);
                                              try {
                                                await api.previewBacklinkAction(act.id);
                                                onNotify(`Preview completed for #${act.id}`);
                                                await load();
                                              } catch (err) {
                                                onNotify(
                                                  err instanceof Error ? err.message : "Preview failed",
                                                  "error"
                                                );
                                              } finally {
                                                setBusyActionId(null);
                                              }
                                            }}
                                          />
                                        )}
                                      {act.status === "pending_approval" && !isBlocked && (
                                        <Button
                                          variant="primary"
                                          size="sm"
                                          isLoading={busyActionId === act.id}
                                          label="Approve & Queue"
                                          onClick={async () => {
                                            setBusyActionId(act.id);
                                            try {
                                              await api.approveBacklinkAction(act.id, {
                                                enqueue_execution: true,
                                              });
                                              onNotify(`Action #${act.id} approved & queued`);
                                              await load();
                                              onDomainUpdated();
                                            } catch (err) {
                                              onNotify(
                                                err instanceof Error ? err.message : "Approval failed",
                                                "error"
                                              );
                                            } finally {
                                              setBusyActionId(null);
                                            }
                                          }}
                                        />
                                      )}
                                      {(act.status === "approved" || act.status === "failed") &&
                                        !isBlocked && (
                                          <Button
                                            variant="primary"
                                            size="sm"
                                            isLoading={busyActionId === act.id}
                                            icon={<Icon icon={Play} size="xsm" />}
                                            label="Execute Now"
                                            onClick={async () => {
                                              setBusyActionId(act.id);
                                              try {
                                                await api.executeBacklinkAction(act.id);
                                                onNotify(`Execution finished for #${act.id}`);
                                                await load();
                                                onDomainUpdated();
                                              } catch (err) {
                                                onNotify(
                                                  err instanceof Error ? err.message : "Execution failed",
                                                  "error"
                                                );
                                              } finally {
                                                setBusyActionId(null);
                                              }
                                            }}
                                          />
                                        )}
                                      <Button
                                        variant="secondary"
                                        size="sm"
                                        icon={<Icon icon={Monitor} size="xsm" />}
                                        label="Live Browser"
                                        onClick={() =>
                                          onOpenLiveBrowser(act.last_paused_url || act.target_url, act.id)
                                        }
                                      />
                                      {(act.status === "submitted" || act.status === "verified_live") && (
                                        <Button
                                          variant="secondary"
                                          size="sm"
                                          isLoading={busyActionId === act.id}
                                          label="Verify Live Link"
                                          onClick={async () => {
                                            setBusyActionId(act.id);
                                            try {
                                              await api.verifyBacklinkAction(act.id);
                                              onNotify(`Verified live link for #${act.id}`);
                                              await load();
                                              onDomainUpdated();
                                            } catch (err) {
                                              onNotify(
                                                err instanceof Error ? err.message : "Verify failed",
                                                "error"
                                              );
                                            } finally {
                                              setBusyActionId(null);
                                            }
                                          }}
                                        />
                                      )}
                                    </HStack>
                                  </VStack>
                                </Card>
                              );
                            })}
                          </VStack>
                        )}
                      </VStack>
                    </Section>

                    {/* 4. Timeline & Sent Email History */}
                    <Section padding={4} variant="section">
                      <VStack gap={3}>
                        <Heading level={3}>Recent Activity & Timeline ({data.timeline.length})</Heading>
                        {data.timeline.length === 0 ? (
                          <Text type="supporting" color="secondary">
                            No activity recorded yet for {domain.domain}.
                          </Text>
                        ) : (
                          <VStack gap={2}>
                            {data.timeline.slice(0, 15).map((ev, idx) => (
                              <HStack
                                key={`${ev.type}-${idx}`}
                                justify="between"
                                align="start"
                                gap={3}
                              >
                                <VStack gap={0}>
                                  <Text type="label">{ev.title}</Text>
                                  {ev.detail && (
                                    <Text type="supporting" color="secondary">
                                      {ev.detail}
                                    </Text>
                                  )}
                                </VStack>
                                <Text type="supporting" color="secondary" hasTabularNumbers>
                                  {formatTime(ev.ts)}
                                </Text>
                              </HStack>
                            ))}
                          </VStack>
                        )}
                      </VStack>
                    </Section>
                  </VStack>
                }
                end={
                  <LayoutPanel width={380} padding={0}>
                    <VStack gap={4}>
                      {/* Contacts & Outreach Drafts in Front */}
                      <Section padding={4} variant="section">
                        <VStack gap={3}>
                          <HStack justify="between" align="center">
                            <Heading level={4}>Contacts ({data.contacts.length})</Heading>
                            <Button
                              variant="secondary"
                              size="sm"
                              icon={<Icon icon={Plus} size="xsm" />}
                              label={showAddContact ? "Cancel" : "Add"}
                              onClick={() => setShowAddContact((v) => !v)}
                            />
                          </HStack>

                          {showAddContact && (
                            <Card padding={3} elevation="low">
                              <VStack gap={2}>
                                <TextInput
                                  label="Email"
                                  value={newContactEmail}
                                  onChange={setNewContactEmail}
                                  placeholder="editor@domain.com"
                                  isRequired
                                />
                                <TextInput
                                  label="Name (optional)"
                                  value={newContactName}
                                  onChange={setNewContactName}
                                  placeholder="Editorial Team"
                                />
                                <Button
                                  variant="primary"
                                  size="sm"
                                  isLoading={addingContact}
                                  label="Save Contact"
                                  onClick={() => void handleAddContact()}
                                />
                              </VStack>
                            </Card>
                          )}

                          {data.contacts.length === 0 ? (
                            <Text type="supporting" color="secondary">
                              No contact emails found yet.
                            </Text>
                          ) : (
                            <VStack gap={2}>
                              {data.contacts.map((c) => (
                                <Card key={`${c.prospect_id}-${c.email}`} padding={3} elevation="low">
                                  <VStack gap={1.5}>
                                    <HStack justify="between" align="center" gap={1}>
                                      <Text type="label">{c.email}</Text>
                                      <StatusBadge status={c.verification_status} />
                                    </HStack>
                                    <ProgressBar
                                      label="Deliverability"
                                      isLabelHidden
                                      value={c.deliverability_score}
                                      max={100}
                                      variant={
                                        c.deliverability_score >= 70
                                          ? "success"
                                          : c.deliverability_score >= 45
                                            ? "warning"
                                            : "accent"
                                      }
                                    />
                                    <HStack gap={1.5} wrap="wrap">
                                      <Button
                                        variant="secondary"
                                        size="sm"
                                        isDisabled={isBlocked}
                                        label="Verify"
                                        onClick={async () => {
                                          try {
                                            await api.verifyProspect(c.prospect_id, true);
                                            onNotify(`Verified ${c.email}`);
                                            await load();
                                            onDomainUpdated();
                                          } catch (err) {
                                            onNotify(
                                              err instanceof Error ? err.message : "Verify failed",
                                              "error"
                                            );
                                          }
                                        }}
                                      />
                                      <Button
                                        variant="primary"
                                        size="sm"
                                        isDisabled={isBlocked}
                                        label="Draft"
                                        onClick={async () => {
                                          try {
                                            const d = await api.createDraft({ prospect_id: c.prospect_id });
                                            onNotify(`Draft #${d.id} created`);
                                            await load();
                                          } catch (err) {
                                            onNotify(
                                              err instanceof Error ? err.message : "Draft failed",
                                              "error"
                                            );
                                          }
                                        }}
                                      />
                                      {onOpenMailboxCompose && !isBlocked && (
                                        <Button
                                          variant="ghost"
                                          size="sm"
                                          label="Mail"
                                          onClick={() => onOpenMailboxCompose(c.email)}
                                        />
                                      )}
                                    </HStack>
                                  </VStack>
                                </Card>
                              ))}
                            </VStack>
                          )}

                          {data.drafts.length > 0 && (
                            <>
                              <Divider />
                              <Heading level={4}>Drafts ({data.drafts.length})</Heading>
                              <VStack gap={1.5}>
                                {data.drafts.slice(0, 5).map((d) => (
                                  <HStack key={d.id} justify="between" align="center" gap={2}>
                                    <Text type="supporting">
                                      #{d.id} Step {d.step_number}: {d.subject}
                                    </Text>
                                    <StatusBadge status={d.status} />
                                  </HStack>
                                ))}
                              </VStack>
                            </>
                          )}
                        </VStack>
                      </Section>

                      {/* Saved Profiles & Vault */}
                      <Section padding={4} variant="section">
                        <VStack gap={3}>
                          <HStack justify="between" align="center">
                            <Heading level={4}>
                              Saved Logins & Vault ({data.credentials.length})
                            </Heading>
                            <Button
                              variant="secondary"
                              size="sm"
                              icon={<Icon icon={Plus} size="xsm" />}
                              label={showAddCred ? "Cancel" : "Add Login"}
                              onClick={() => setShowAddCred((v) => !v)}
                            />
                          </HStack>

                          {showAddCred && (
                            <Card padding={3} elevation="low">
                              <VStack gap={2}>
                                <TextInput
                                  label="Platform Name"
                                  value={credPlatform}
                                  onChange={setCredPlatform}
                                  placeholder={domain.domain}
                                />
                                <TextInput
                                  label="Portal URL"
                                  value={credPortalUrl}
                                  onChange={setCredPortalUrl}
                                  isRequired
                                />
                                <TextInput
                                  label="Login URL (optional)"
                                  value={credLoginUrl}
                                  onChange={setCredLoginUrl}
                                />
                                <TextInput
                                  label="Public Profile URL (optional)"
                                  value={credProfileUrl}
                                  onChange={setCredProfileUrl}
                                />
                                <TextInput
                                  label="Login Email"
                                  value={credEmail}
                                  onChange={setCredEmail}
                                  isRequired
                                />
                                <TextInput
                                  label="Username / Handle"
                                  value={credUsername}
                                  onChange={setCredUsername}
                                />
                                <TextInput
                                  label="Password (encrypted in Vault)"
                                  type="password"
                                  value={credPassword}
                                  onChange={setCredPassword}
                                />
                                <Button
                                  variant="primary"
                                  size="sm"
                                  isLoading={savingCred}
                                  label="Save to Vault"
                                  onClick={() => void handleAddCredential()}
                                />
                              </VStack>
                            </Card>
                          )}

                          {data.credentials.length === 0 ? (
                            <Text type="supporting" color="secondary">
                              No saved portal credentials yet.
                            </Text>
                          ) : (
                            <VStack gap={2}>
                              {data.credentials.map((cred) => {
                                const rev = revealed[cred.id];
                                const profHref = normalizeExternalHttpUrl(
                                  cred.profile_url || cred.portal_url
                                );
                                return (
                                  <Card key={cred.id} padding={3} elevation="low">
                                    <VStack gap={2}>
                                      <HStack justify="between" align="center">
                                        <Text type="label">{cred.platform_name}</Text>
                                        <StatusBadge status={cred.verification_status} />
                                      </HStack>
                                      <Text type="supporting" color="secondary">
                                        {cred.login_email}
                                        {cred.username ? ` · @${cred.username}` : ""}
                                      </Text>
                                      <HStack gap={1.5} align="center" wrap="wrap">
                                        <Button
                                          variant="ghost"
                                          size="sm"
                                          icon={<Icon icon={ClipboardCopy} size="xsm" />}
                                          label="Copy Email"
                                          onClick={() => void handleCopyText("Email", cred.login_email)}
                                        />
                                        {cred.has_password && (
                                          <>
                                            <Button
                                              variant="secondary"
                                              size="sm"
                                              icon={<Icon icon={rev ? EyeOff : Eye} size="xsm" />}
                                              label={rev ? "Hide" : "Reveal"}
                                              onClick={() => {
                                                if (rev) {
                                                  setRevealed((p) => {
                                                    const c = { ...p };
                                                    delete c[cred.id];
                                                    return c;
                                                  });
                                                } else {
                                                  void handleRevealPassword(cred, false);
                                                }
                                              }}
                                            />
                                            <Button
                                              variant="secondary"
                                              size="sm"
                                              label="Copy Pass"
                                              onClick={() => void handleRevealPassword(cred, true)}
                                            />
                                          </>
                                        )}
                                        {profHref && (
                                          <Link
                                            href={profHref}
                                            isExternalLink
                                            target="_blank"
                                            rel="noopener noreferrer"
                                          >
                                            Profile
                                          </Link>
                                        )}
                                      </HStack>
                                      {rev && (
                                        <Text type="code">{rev}</Text>
                                      )}
                                      <HStack gap={2} wrap="wrap">
                                        <CheckboxInput
                                          label="Login OK"
                                          size="sm"
                                          value={cred.login_verified}
                                          onChange={(val) =>
                                            void handleVerifyCredToggle(cred, { login_verified: val })
                                          }
                                        />
                                        <CheckboxInput
                                          label="Profile URL"
                                          size="sm"
                                          value={cred.profile_url_verified}
                                          onChange={(val) =>
                                            void handleVerifyCredToggle(cred, {
                                              profile_url_verified: val,
                                            })
                                          }
                                        />
                                      </HStack>
                                    </VStack>
                                  </Card>
                                );
                              })}
                            </VStack>
                          )}
                        </VStack>
                      </Section>

                      {/* Domain Metadata & Notes (Compact Collapsible Below Fold) */}
                      <Section padding={4} variant="muted">
                        <VStack gap={3}>
                          <HStack justify="between" align="center">
                            <Heading level={4}>Metadata & Notes</Heading>
                            <Button
                              variant="ghost"
                              size="sm"
                              label={showMetaEditor ? "Hide Editor" : "Edit Metadata"}
                              onClick={() => setShowMetaEditor((v) => !v)}
                            />
                          </HStack>
                          {domain.notes && !showMetaEditor && (
                            <Text type="supporting" color="secondary">
                              {domain.notes}
                            </Text>
                          )}
                          {showMetaEditor && (
                            <FormLayout>
                              <VStack gap={2}>
                                <Selector
                                  label="Site Type"
                                  size="sm"
                                  options={SITE_TYPE_OPTIONS}
                                  value={siteTypeEdit}
                                  onChange={(v) => setSiteTypeEdit(v || "website")}
                                />
                                <Selector
                                  label="Domain Status"
                                  size="sm"
                                  options={DOMAIN_STATUS_OPTIONS}
                                  value={statusEdit}
                                  onChange={(v) => setStatusEdit(v || "discovered")}
                                />
                                <NumberInput
                                  label="Priority (0-100)"
                                  size="sm"
                                  min={0}
                                  max={100}
                                  isIntegerOnly
                                  hasNumberSteppers
                                  value={priorityEdit}
                                  onChange={setPriorityEdit}
                                />
                                <TextInput
                                  label="Tags (comma-separated)"
                                  size="sm"
                                  value={tagsEdit}
                                  onChange={setTagsEdit}
                                />
                                <TextInput
                                  label="Reminder Date"
                                  placeholder="YYYY-MM-DD"
                                  size="sm"
                                  value={reminderEdit}
                                  onChange={setReminderEdit}
                                />
                                <TextArea
                                  label="Notes"
                                  value={notesEdit}
                                  onChange={setNotesEdit}
                                  rows={3}
                                />
                                <Button
                                  variant="primary"
                                  size="sm"
                                  isLoading={savingMeta}
                                  label="Save Metadata"
                                  onClick={() => void handleSaveMeta()}
                                />
                              </VStack>
                            </FormLayout>
                          )}
                        </VStack>
                      </Section>
                    </VStack>
                  </LayoutPanel>
                }
              />
            </VStack>
          )}
        </VStack>
      </Layout>

      {/* Omit & Discard Confirmation Dialog */}
      <Dialog isOpen={showOmitDialog} onOpenChange={setShowOmitDialog}>
        <Layout
          height="auto"
          padding={0}
          header={
            <DialogHeader
              title={`Omit & Discard ${domain?.domain ?? "Domain"}?`}
              subtitle="Suppresses this domain permanently, cancels queued jobs/drafts/actions, and closes its open Chromium tabs."
              onOpenChange={setShowOmitDialog}
              hasDivider
            />
          }
          content={
            <LayoutContent padding={4}>
              <VStack gap={3}>
                <Selector
                  label="Reason"
                  options={OMIT_REASON_OPTIONS}
                  value={omitReason}
                  onChange={(v) => setOmitReason(v || "ip_blocked")}
                />
                <TextArea
                  label="Operator Notes (optional)"
                  value={omitNotes}
                  onChange={setOmitNotes}
                  placeholder="e.g. Cloudflare Error 1020 IP blocked on VPS"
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
                  onClick={() => setShowOmitDialog(false)}
                />
                <Button
                  variant="destructive"
                  size="sm"
                  isLoading={omitting}
                  label="Omit & Discard Domain"
                  onClick={() => void handleOmitDomain()}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      {/* Action Inspector Drawer */}
      <Sheet
        open={inspectedAction !== null}
        onOpenChange={(open) => {
          if (!open) setInspectedAction(null);
        }}
        title={
          inspectedAction
            ? `Action #${inspectedAction.id} · ${inspectedAction.target_domain}`
            : "Backlink Action"
        }
        subtitle={inspectedAction?.target_url}
        widthClass="sm:max-w-4xl"
      >
        {inspectedAction && (
          <VStack gap={4}>
            <HStack justify="between" gap={2} align="center" wrap="wrap">
              <HStack gap={1.5} align="center" wrap="wrap">
                <Badge variant="info" label={formatFunnelLabel(inspectedAction.funnel)} />
                <StatusBadge status={inspectedAction.status} />
                {inspectedAction.rel_attribute && (
                  <StatusBadge status={inspectedAction.rel_attribute} />
                )}
                {inspectedAction.result_url && (
                  <Link
                    href={normalizeExternalHttpUrl(inspectedAction.result_url) ?? inspectedAction.result_url}
                    isExternalLink
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    Open Result URL
                  </Link>
                )}
              </HStack>
              <HStack gap={1.5} align="center" wrap="wrap">
                <Button
                  variant="secondary"
                  size="sm"
                  isLoading={busyActionId === inspectedAction.id}
                  icon={<Icon icon={RotateCcw} size="xsm" />}
                  label="Start Over"
                  onClick={() => void handleStartOverAction(inspectedAction.id, false)}
                />
                {(inspectedAction.domain_session?.has_storage_state ||
                  inspectedAction.domain_session?.has_portal_creds) && (
                  <Button
                    variant="secondary"
                    size="sm"
                    isLoading={busyActionId === inspectedAction.id}
                    icon={<Icon icon={RotateCcw} size="xsm" />}
                    label="Start Over + Clear Session"
                    onClick={() => void handleStartOverAction(inspectedAction.id, true)}
                  />
                )}
              </HStack>
            </HStack>

            <ActionPayloadInspector
              action={inspectedAction}
              payloadDraft={payloadDraft}
              onPayloadDraftChange={setPayloadDraft}
              onSavePayload={handleSavePayload}
              onRegeneratePayload={handleRegeneratePayload}
              isSaving={savingPayload}
              isRegenerating={regeneratingPayload}
            />
          </VStack>
        )}
      </Sheet>
    </>
  );
}
