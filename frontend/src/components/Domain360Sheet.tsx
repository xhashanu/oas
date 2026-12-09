import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  ClipboardCopy,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Mail,
  Monitor,
  Plus,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Trash2,
} from "lucide-react";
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
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  Domain360Response,
  NextBestPlay,
  PortalCredentialItem,
} from "../api/client";
import { Sheet } from "./Sheet";
import { formatTime, LoadingState, StatusBadge } from "./ui";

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

export function Domain360Sheet({
  domainId,
  onClose,
  onUpdated,
  onNavigate,
  onOpenSeoAudit,
  onOpenLiveBrowser,
  onOpenMailboxCompose,
  onNotify,
}: {
  domainId: number | null;
  onClose: () => void;
  onUpdated: () => void;
  onNavigate: (tab: string) => void;
  onOpenSeoAudit?: (url: string) => void;
  onOpenLiveBrowser: (url: string, actionId?: number) => void;
  onOpenMailboxCompose?: (email: string) => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [data, setData] = useState<Domain360Response | null>(null);
  const [loading, setLoading] = useState(false);
  const [activeTab, setActiveTab] = useState<
    "summary" | "opportunities" | "contacts" | "profiles" | "timeline"
  >("summary");

  // Header metadata editing
  const [statusEdit, setStatusEdit] = useState("discovered");
  const [siteTypeEdit, setSiteTypeEdit] = useState("website");
  const [priorityEdit, setPriorityEdit] = useState(50);
  const [tagsEdit, setTagsEdit] = useState("");
  const [notesEdit, setNotesEdit] = useState("");
  const [reminderEdit, setReminderEdit] = useState("");
  const [savingMeta, setSavingMeta] = useState(false);
  const [verifyingLinks, setVerifyingLinks] = useState(false);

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
    if (!domainId) {
      setData(null);
      return;
    }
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
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to load Domain 360", "error");
    } finally {
      setLoading(false);
    }
  }, [domainId, onNotify]);

  useEffect(() => {
    void load();
  }, [load]);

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
      onUpdated();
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
      onUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Link check failed", "error");
    } finally {
      setVerifyingLinks(false);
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
        onUpdated();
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
          onUpdated();
        } else {
          setActiveTab("profiles");
        }
        return;
      }
      if (play.action_type === "approve_and_execute_action" && play.payload?.action_id) {
        const actionId = Number(play.payload.action_id);
        await api.approveBacklinkAction(actionId, { enqueue_execution: true });
        onNotify(`Action #${actionId} approved & queued`);
        await load();
        onUpdated();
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
        onUpdated();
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
      onUpdated();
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
      onUpdated();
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
      onUpdated();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save credential", "error");
    } finally {
      setSavingCred(false);
    }
  };

  const domain = data?.domain;

  return (
    <Sheet
      open={domainId !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={domain ? `${domain.domain} — Domain 360° Hub` : "Domain 360° Hub"}
      subtitle={
        domain
          ? `${domain.display_name || domain.domain} · ${domain.links_live_count} live link(s) · ${
              domain.saved_profiles_count ?? data?.credentials.length ?? 0
            } profile(s)`
          : undefined
      }
      widthClass="max-w-4xl"
    >
      {loading && !data ? (
        <LoadingState text="Loading Domain 360° intelligence..." />
      ) : !data || !domain ? (
        <EmptyState
          title="Domain not selected"
          description="Choose a domain row to inspect all funnels, wins, contacts, and saved profiles."
        />
      ) : (
        <VStack gap={4}>
          {/* Domain Header & Intelligence Bar */}
          <Section variant="muted" padding={4}>
            <VStack gap={3}>
              <HStack justify="between" align="center" gap={2} wrap="wrap">
                <HStack gap={2} align="center" wrap="wrap">
                  <Heading level={3}>{domain.domain}</Heading>
                  <StatusBadge status={domain.status} />
                  <Badge variant="neutral" label={domain.site_type} />
                  <Badge variant="info" label={`Priority ${domain.priority_score}`} />
                </HStack>
                <HStack gap={2} align="center" wrap="wrap">
                  <Button
                    variant="secondary"
                    size="sm"
                    isLoading={verifyingLinks}
                    icon={<Icon icon={RefreshCw} size="xsm" />}
                    label="Check Live Links"
                    onClick={() => void handleVerifyDomainLinks()}
                  />
                  <Button
                    variant="secondary"
                    size="sm"
                    icon={<Icon icon={Monitor} size="xsm" />}
                    label="Open Browser"
                    onClick={() => onOpenLiveBrowser(`https://${domain.domain}`)}
                  />
                </HStack>
              </HStack>

              {/* Live Intel Chips */}
              <HStack gap={2} align="center" wrap="wrap">
                <Badge
                  variant="neutral"
                  label={`MX: ${domain.mx_provider || domain.email_intel?.mx_provider || "Unknown"}`}
                />
                <Badge
                  variant={
                    (domain.is_catch_all ?? domain.email_intel?.is_catch_all) ? "warning" : "neutral"
                  }
                  label={`Catch-All: ${
                    (domain.is_catch_all ?? domain.email_intel?.is_catch_all) === true
                      ? "Yes"
                      : (domain.is_catch_all ?? domain.email_intel?.is_catch_all) === false
                        ? "No"
                        : "Unknown"
                  }`}
                />
                <Badge variant="neutral" label={`robots.txt: ${domain.robots_txt_status || "unknown"}`} />
                <Badge
                  variant={domain.links_live_count > 0 ? "success" : "neutral"}
                  label={`Live Links: ${domain.links_live_count} (${domain.dofollow_count} dofollow)`}
                />
                <Badge
                  variant={(data.credentials.length ?? 0) > 0 ? "info" : "neutral"}
                  label={`Saved Profiles: ${data.credentials.length}`}
                />
                {(domain.tags ?? []).map((t) => (
                  <Badge key={t} variant="info" label={`#${t}`} />
                ))}
              </HStack>

              {/* Inline Editable Classification / Status / Priority / Tags */}
              <Grid columns={{ minWidth: 160, max: 4 }} gap={2}>
                <Selector
                  label="Classification"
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
                  placeholder="directory, ai-tools, high-dr"
                />
              </Grid>
              <HStack justify="end">
                <Button
                  variant="primary"
                  size="sm"
                  isLoading={savingMeta}
                  label="Save Domain Attributes"
                  onClick={() => void handleSaveMeta()}
                />
              </HStack>
            </VStack>
          </Section>

          {/* 5-Tab Navigation */}
          <TabList
            value={activeTab}
            onChange={(val) => setActiveTab(val as typeof activeTab)}
            hasDivider
          >
            <Tab value="summary" label="Summary & Plays" />
            <Tab
              value="opportunities"
              label="Opportunities"
              endContent={<Badge variant="neutral" label={String(data.opportunities.length)} />}
            />
            <Tab
              value="contacts"
              label="Contacts"
              endContent={<Badge variant="neutral" label={String(data.contacts.length)} />}
            />
            <Tab
              value="profiles"
              label="Profiles & Sessions"
              endContent={<Badge variant="neutral" label={String(data.credentials.length)} />}
            />
            <Tab value="timeline" label="Timeline & Notes" />
          </TabList>

          {/* TAB 1: Summary — Achieved vs Next Best Plays */}
          {activeTab === "summary" && (
            <VStack gap={4}>
              {/* Achieved Wins */}
              <Card padding={4} elevation="low">
                <VStack gap={3}>
                  <HStack justify="between" align="center">
                    <HStack gap={2} align="center">
                      <Icon icon={CheckCircle2} size="sm" color="success" />
                      <Heading level={4}>What&apos;s Achieved</Heading>
                    </HStack>
                    <Badge
                      variant={
                        data.achieved.live_links.length + data.achieved.verified_profiles.length > 0
                          ? "success"
                          : "neutral"
                      }
                      label={`${data.achieved.live_links.length} links · ${data.achieved.verified_profiles.length} profiles`}
                    />
                  </HStack>
                  <Divider />
                  {data.achieved.live_links.length === 0 &&
                  data.achieved.verified_profiles.length === 0 &&
                  data.achieved.merged_prs.length === 0 &&
                  data.achieved.positive_replies.length === 0 ? (
                    <Text type="supporting" color="secondary">
                      No verified wins yet on this domain. Launch one of the Next Best Plays below.
                    </Text>
                  ) : (
                    <VStack gap={2}>
                      {data.achieved.live_links.map((lk) => (
                        <Section key={`${lk.source_type}-${lk.source_id}`} variant="muted" padding={3}>
                          <HStack justify="between" align="center" gap={2} wrap="wrap">
                            <VStack gap={0.5}>
                              <HStack gap={1.5} align="center" wrap="wrap">
                                <Badge variant="success" label={lk.rel_attribute} />
                                <Badge variant="info" label={lk.funnel} />
                                {lk.anchor_text && <Text type="label">{lk.anchor_text}</Text>}
                              </HStack>
                              <Link href={lk.result_url} target="_blank" rel="noopener noreferrer">
                                {lk.result_url}
                              </Link>
                            </VStack>
                            <Text type="supporting" color="secondary">
                              Verified {formatTime(lk.verified_at)}
                            </Text>
                          </HStack>
                        </Section>
                      ))}
                      {data.achieved.verified_profiles.map((prof) => (
                        <Section key={`prof-${prof.id}`} variant="muted" padding={3}>
                          <HStack justify="between" align="center" gap={2} wrap="wrap">
                            <VStack gap={0.5}>
                              <HStack gap={1.5} align="center">
                                <Badge variant="success" label={prof.verification_status} />
                                <Text type="label">{prof.platform_name}</Text>
                              </HStack>
                              {prof.profile_url && (
                                <Link href={prof.profile_url} target="_blank" rel="noopener noreferrer">
                                  {prof.profile_url}
                                </Link>
                              )}
                            </VStack>
                            <Text type="supporting" color="secondary">
                              {prof.login_email}
                            </Text>
                          </HStack>
                        </Section>
                      ))}
                      {data.achieved.positive_replies.map((rep) => (
                        <Section key={`rep-${rep.id}`} variant="muted" padding={3}>
                          <HStack justify="between" align="center" gap={2}>
                            <Badge variant="success" label={`Reply: ${rep.classification}`} />
                            <Text type="supporting" color="secondary">
                              {rep.subject || rep.from_email}
                            </Text>
                          </HStack>
                        </Section>
                      ))}
                    </VStack>
                  )}
                </VStack>
              </Card>

              {/* Next Best Plays */}
              <Card padding={4} elevation="low">
                <VStack gap={3}>
                  <HStack justify="between" align="center">
                    <HStack gap={2} align="center">
                      <Icon icon={Sparkles} size="sm" color="accent" />
                      <Heading level={4}>Next Best Plays (Automated Gap Engine)</Heading>
                    </HStack>
                    <Badge variant="info" label={`${data.next_plays.length} recommended`} />
                  </HStack>
                  <Divider />
                  {data.next_plays.length === 0 ? (
                    <EmptyState
                      title="No Gaps Detected"
                      description="All obvious funnels and link verifications are up to date for this domain."
                      isCompact
                    />
                  ) : (
                    <VStack gap={2}>
                      {data.next_plays.map((play) => (
                        <Section key={play.id} variant="muted" padding={3}>
                          <HStack justify="between" align="center" gap={3} wrap="wrap">
                            <VStack gap={0.5}>
                              <HStack gap={1.5} align="center" wrap="wrap">
                                <Badge variant="info" label={play.funnel} />
                                <Text type="label">{play.title}</Text>
                              </HStack>
                              <Text type="supporting" color="secondary">
                                {play.reason}
                              </Text>
                            </VStack>
                            <Button
                              variant="primary"
                              size="sm"
                              label="Run Play"
                              onClick={() => void handlePlayAction(play)}
                            />
                          </HStack>
                        </Section>
                      ))}
                    </VStack>
                  )}
                </VStack>
              </Card>
            </VStack>
          )}

          {/* TAB 2: Opportunities & Actions */}
          {activeTab === "opportunities" && (
            <VStack gap={3}>
              {data.opportunities.length === 0 ? (
                <EmptyState
                  title="No Opportunities Recorded"
                  description="Run Discovery Runner in Backlink Studio or add a manual prospect."
                  isCompact
                  actions={
                    <Button
                      variant="primary"
                      size="sm"
                      label="Open Backlink Studio"
                      onClick={() => onNavigate("backlinks?subtab=discovery")}
                    />
                  }
                />
              ) : (
                data.opportunities.map((opp) => (
                  <Card key={`${opp.kind}-${opp.id}`} padding={4} elevation="low">
                    <VStack gap={2}>
                      <HStack justify="between" align="center" gap={2} wrap="wrap">
                        <HStack gap={1.5} align="center" wrap="wrap">
                          <Badge variant="info" label={opp.funnel} />
                          <Badge variant="neutral" label={opp.kind === "prospect" ? "Email / Link" : "Funnel Action"} />
                          <StatusBadge status={opp.status} />
                          {opp.rel_attribute && <Badge variant="neutral" label={opp.rel_attribute} />}
                          {opp.email_verification_status && (
                            <StatusBadge status={opp.email_verification_status} />
                          )}
                        </HStack>
                        <Text type="supporting" color="secondary">
                          {formatTime(opp.updated_at)}
                        </Text>
                      </HStack>

                      <Link href={opp.target_url} target="_blank" rel="noopener noreferrer">
                        {opp.target_url}
                      </Link>
                      {opp.broken_url && (
                        <Text type="supporting" color="secondary">
                          Broken URL: {opp.broken_url}
                        </Text>
                      )}
                      {opp.result_url && (
                        <Text type="supporting" color="primary">
                          Result URL:{" "}
                          <Link href={opp.result_url} target="_blank" rel="noopener noreferrer">
                            {opp.result_url}
                          </Link>
                        </Text>
                      )}
                      {opp.needs_human_reason && (
                        <Banner status="warning" title="Human Action Needed" description={opp.needs_human_reason} />
                      )}

                      <HStack gap={2} align="center" wrap="wrap">
                        {opp.kind === "backlink_action" ? (
                          <>
                            {opp.status === "pending_approval" && (
                              <Button
                                variant="primary"
                                size="sm"
                                label="Approve & Queue"
                                onClick={async () => {
                                  await api.approveBacklinkAction(opp.id, { enqueue_execution: true });
                                  onNotify(`Action #${opp.id} approved`);
                                  await load();
                                  onUpdated();
                                }}
                              />
                            )}
                            {(opp.status === "approved" || opp.status === "failed") && (
                              <Button
                                variant="secondary"
                                size="sm"
                                label="Run / Retry Now"
                                onClick={async () => {
                                  await api.executeBacklinkAction(opp.id);
                                  onNotify(`Execution triggered for #${opp.id}`);
                                  await load();
                                  onUpdated();
                                }}
                              />
                            )}
                            {opp.status === "needs_human_action" && (
                              <Button
                                variant="primary"
                                size="sm"
                                label="Take Control in Browser"
                                onClick={() => onOpenLiveBrowser(opp.last_paused_url || opp.target_url, opp.id)}
                              />
                            )}
                            {(opp.status === "submitted" || opp.status === "verified_live") && (
                              <Button
                                variant="secondary"
                                size="sm"
                                label="Verify Live Link"
                                onClick={async () => {
                                  await api.verifyBacklinkAction(opp.id);
                                  onNotify(`Link verified for #${opp.id}`);
                                  await load();
                                  onUpdated();
                                }}
                              />
                            )}
                          </>
                        ) : (
                          <>
                            <Button
                              variant="secondary"
                              size="sm"
                              icon={<Icon icon={ShieldCheck} size="xsm" />}
                              label="Verify Contact"
                              onClick={async () => {
                                await api.verifyProspect(opp.id, true);
                                onNotify(`Verified contact for prospect #${opp.id}`);
                                await load();
                                onUpdated();
                              }}
                            />
                            <Button
                              variant="primary"
                              size="sm"
                              label="Generate Draft"
                              onClick={async () => {
                                const draft = await api.createDraft({ prospect_id: opp.id });
                                onNotify(`Created Draft #${draft.id}`);
                                await load();
                                onUpdated();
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
                          </>
                        )}
                      </HStack>
                    </VStack>
                  </Card>
                ))
              )}
            </VStack>
          )}

          {/* TAB 3: Contacts & Email Outreach */}
          {activeTab === "contacts" && (
            <VStack gap={3}>
              <HStack justify="between" align="center" wrap="wrap" gap={2}>
                <HStack gap={2} align="center" wrap="wrap">
                  <Text type="label">Known Contacts</Text>
                  {domain.email_intel?.learned_pattern && (
                    <Badge
                      variant="info"
                      label={`Learned pattern: ${domain.email_intel.learned_pattern}`}
                    />
                  )}
                </HStack>
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<Icon icon={Plus} size="xsm" />}
                  label={showAddContact ? "Cancel" : "Add Contact"}
                  onClick={() => setShowAddContact((v) => !v)}
                />
              </HStack>

              {showAddContact && (
                <Card padding={4} elevation="low">
                  <FormLayout>
                    <Grid columns={2} gap={3}>
                      <TextInput
                        label="Contact Email"
                        value={newContactEmail}
                        onChange={setNewContactEmail}
                        placeholder="editor@domain.com"
                      />
                      <TextInput
                        label="Contact Name"
                        value={newContactName}
                        onChange={setNewContactName}
                        placeholder="Alex Rivera"
                      />
                    </Grid>
                  </FormLayout>
                  <HStack justify="end">
                    <Button
                      variant="primary"
                      size="sm"
                      isLoading={addingContact}
                      label="Save Contact"
                      onClick={() => void handleAddContact()}
                    />
                  </HStack>
                </Card>
              )}

              {data.contacts.length === 0 ? (
                <EmptyState
                  title="No Contacts Found"
                  description="Add a manual email contact above or launch Contact Form Funnel if none exists."
                  isCompact
                />
              ) : (
                data.contacts.map((c) => (
                  <Card key={`${c.prospect_id}-${c.email}`} padding={4} elevation="low">
                    <VStack gap={2}>
                      <HStack justify="between" align="center" gap={2} wrap="wrap">
                        <HStack gap={2} align="center" wrap="wrap">
                          <Text type="label">{c.email}</Text>
                          {c.is_primary && <Badge variant="info" label="Primary" />}
                          <StatusBadge status={c.verification_status || "unverified"} />
                          {c.is_catch_all && <Badge variant="warning" label="Catch-All" />}
                        </HStack>
                        <Text type="supporting" color="secondary">
                          {c.name || "Unknown"} · {c.source}
                        </Text>
                      </HStack>

                      <ProgressBar
                        label="Deliverability Score"
                        value={c.deliverability_score ?? 0}
                        max={100}
                        hasValueLabel
                        formatValueLabel={(v) => `${v}% deliverability`}
                        variant={
                          c.deliverability_score >= 70
                            ? "success"
                            : c.deliverability_score >= 45
                              ? "warning"
                              : "accent"
                        }
                      />

                      <HStack gap={2} align="center" wrap="wrap">
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<Icon icon={ShieldCheck} size="xsm" />}
                          label="Verify"
                          onClick={async () => {
                            await api.verifyProspect(c.prospect_id, true);
                            onNotify(`Verified ${c.email}`);
                            await load();
                            onUpdated();
                          }}
                        />
                        {!c.is_primary && (
                          <Button
                            variant="ghost"
                            size="sm"
                            label="Promote Primary"
                            onClick={async () => {
                              await api.promoteProspectContact(c.prospect_id, c.email);
                              onNotify(`${c.email} promoted to primary`);
                              await load();
                              onUpdated();
                            }}
                          />
                        )}
                        <Button
                          variant="primary"
                          size="sm"
                          label="Draft Sequence"
                          onClick={async () => {
                            const draft = await api.createDraft({ prospect_id: c.prospect_id });
                            onNotify(`Draft #${draft.id} created for ${c.email}`);
                            await load();
                            onUpdated();
                          }}
                        />
                        {onOpenMailboxCompose && (
                          <Button
                            variant="secondary"
                            size="sm"
                            icon={<Icon icon={Mail} size="xsm" />}
                            label="Open Inbox"
                            onClick={() => onOpenMailboxCompose(c.email)}
                          />
                        )}
                      </HStack>
                    </VStack>
                  </Card>
                ))
              )}

              {(data.drafts.length > 0 || data.emails_sent.length > 0) && (
                <Card padding={4} elevation="low">
                  <VStack gap={2}>
                    <Heading level={4}>
                      Email History ({data.drafts.length} drafts · {data.emails_sent.length} sent)
                    </Heading>
                    <Divider />
                    {data.emails_sent.map((em) => (
                      <HStack key={em.id} justify="between" align="center" wrap="wrap" gap={2}>
                        <Text type="supporting">
                          Step {em.step_number} → {em.to_email}: {em.subject}
                        </Text>
                        <StatusBadge status={em.status} />
                      </HStack>
                    ))}
                  </VStack>
                </Card>
              )}
            </VStack>
          )}

          {/* TAB 4: Saved Profiles, Credentials & Browser Sessions */}
          {activeTab === "profiles" && (
            <VStack gap={3}>
              <HStack justify="between" align="center" wrap="wrap" gap={2}>
                <HStack gap={2} align="center">
                  <Icon icon={KeyRound} size="sm" />
                  <Heading level={4}>Saved Logins &amp; Profiles</Heading>
                </HStack>
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<Icon icon={Plus} size="xsm" />}
                  label={showAddCred ? "Cancel" : "Add Manual Profile"}
                  onClick={() => setShowAddCred((v) => !v)}
                />
              </HStack>

              {showAddCred && (
                <Card padding={4} elevation="low">
                  <VStack gap={3}>
                    <FormLayout>
                      <Grid columns={2} gap={3}>
                        <TextInput
                          label="Platform Name"
                          value={credPlatform}
                          onChange={setCredPlatform}
                          placeholder="Futurepedia"
                        />
                        <TextInput
                          label="Portal Signup URL"
                          value={credPortalUrl}
                          onChange={setCredPortalUrl}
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
                          placeholder="ops@toolbox24.org"
                        />
                        <TextInput
                          label="Username (optional)"
                          value={credUsername}
                          onChange={setCredUsername}
                        />
                        <TextInput
                          label="Password (encrypted at rest; blank for OTP)"
                          type="password"
                          value={credPassword}
                          onChange={setCredPassword}
                        />
                      </Grid>
                    </FormLayout>
                    <HStack justify="end">
                      <Button
                        variant="primary"
                        size="sm"
                        isLoading={savingCred}
                        label="Save to Vault"
                        onClick={() => void handleAddCredential()}
                      />
                    </HStack>
                  </VStack>
                </Card>
              )}

              {data.credentials.length === 0 ? (
                <EmptyState
                  title="No Saved Credentials for Domain"
                  description="Accounts created by browser-use or added manually appear automatically here."
                  isCompact
                />
              ) : (
                data.credentials.map((cred) => {
                  const plainPw = revealed[cred.id];
                  return (
                    <Card key={cred.id} padding={4} elevation="low">
                      <VStack gap={2}>
                        <HStack justify="between" align="center" gap={2} wrap="wrap">
                          <HStack gap={2} align="center" wrap="wrap">
                            <Text type="label">{cred.platform_name}</Text>
                            <Badge variant="neutral" label={cred.auth_method} />
                            <StatusBadge status={cred.verification_status} />
                            {cred.verified_rel && (
                              <Badge variant="success" label={cred.verified_rel} />
                            )}
                          </HStack>
                          <HStack gap={1.5} align="center" wrap="wrap">
                            <Button
                              variant="ghost"
                              size="sm"
                              icon={<Icon icon={ClipboardCopy} size="xsm" />}
                              label="Copy Email"
                              onClick={() => void handleCopyText("Email", cred.login_email)}
                            />
                            {cred.username && (
                              <Button
                                variant="ghost"
                                size="sm"
                                icon={<Icon icon={ClipboardCopy} size="xsm" />}
                                label="Copy User"
                                onClick={() => void handleCopyText("Username", cred.username)}
                              />
                            )}
                            {cred.has_password && (
                              <>
                                <Button
                                  variant="secondary"
                                  size="sm"
                                  icon={<Icon icon={plainPw ? EyeOff : Eye} size="xsm" />}
                                  label={plainPw ? plainPw : "Copy Password"}
                                  onClick={() => void handleRevealPassword(cred, true)}
                                />
                              </>
                            )}
                          </HStack>
                        </HStack>

                        <HStack gap={3} align="center" wrap="wrap">
                          <Text type="supporting" color="secondary">
                            Email: {cred.login_email}
                          </Text>
                          {cred.login_url && (
                            <Link href={cred.login_url} target="_blank" rel="noopener noreferrer">
                              <HStack gap={1} align="center">
                                <Text type="supporting">Login URL</Text>
                                <Icon icon={ExternalLink} size="xsm" />
                              </HStack>
                            </Link>
                          )}
                          {cred.profile_url && (
                            <Link href={cred.profile_url} target="_blank" rel="noopener noreferrer">
                              <HStack gap={1} align="center">
                                <Text type="supporting">Public Profile</Text>
                                <Icon icon={ExternalLink} size="xsm" />
                              </HStack>
                            </Link>
                          )}
                        </HStack>

                        <HStack gap={4} align="center" wrap="wrap">
                          <CheckboxInput
                            label="Login Works"
                            size="sm"
                            value={cred.login_verified}
                            onChange={(v) => void handleVerifyCredToggle(cred, { login_verified: v })}
                          />
                          <CheckboxInput
                            label="Profile Live"
                            size="sm"
                            value={cred.profile_url_verified}
                            onChange={(v) =>
                              void handleVerifyCredToggle(cred, { profile_url_verified: v })
                            }
                          />
                          <CheckboxInput
                            label="Backlink Verified"
                            size="sm"
                            value={cred.backlink_verified}
                            onChange={(v) =>
                              void handleVerifyCredToggle(cred, { backlink_verified: v })
                            }
                          />
                          <Button
                            variant="secondary"
                            size="sm"
                            label="Run Live Link Check"
                            onClick={() =>
                              void handleVerifyCredToggle(cred, { run_live_link_check: true })
                            }
                          />
                        </HStack>
                      </VStack>
                    </Card>
                  );
                })
              )}

              {/* Active Browser Cookie Sessions */}
              <Card padding={4} elevation="low">
                <VStack gap={2}>
                  <Heading level={4}>Encrypted Browser Cookie Sessions</Heading>
                  <Divider />
                  {data.browser_sessions.length === 0 ? (
                    <Text type="supporting" color="secondary">
                      No stored Playwright session cookies for {domain.domain}.
                    </Text>
                  ) : (
                    data.browser_sessions.map((sess) => (
                      <HStack key={sess.target_domain} justify="between" align="center" gap={2} wrap="wrap">
                        <VStack gap={0.5}>
                          <HStack gap={1.5} align="center">
                            <Badge
                              variant={sess.logged_in_confirmed ? "success" : "info"}
                              label={sess.logged_in_confirmed ? "Logged In" : "Session Cached"}
                            />
                            {sess.hours_remaining !== null && (
                              <Badge variant="neutral" label={`Expires in ${sess.hours_remaining}h`} />
                            )}
                          </HStack>
                          <Text type="supporting" color="secondary">
                            Last used {formatTime(sess.last_used_at || sess.expires_at)}
                          </Text>
                        </VStack>
                        <HStack gap={2}>
                          <Button
                            variant="secondary"
                            size="sm"
                            label="Take Control"
                            onClick={() => onOpenLiveBrowser(sess.profile_url || `https://${domain.domain}`)}
                          />
                          <Button
                            variant="destructive"
                            size="sm"
                            icon={<Icon icon={Trash2} size="xsm" />}
                            label="Clear Session"
                            onClick={async () => {
                              await api.clearBacklinkSession(domain.domain);
                              onNotify(`Cleared browser session for ${domain.domain}`);
                              await load();
                              onUpdated();
                            }}
                          />
                        </HStack>
                      </HStack>
                    ))
                  )}
                </VStack>
              </Card>
            </VStack>
          )}

          {/* TAB 5: Activity Timeline & Notes */}
          {activeTab === "timeline" && (
            <VStack gap={4}>
              <Card padding={4} elevation="low">
                <VStack gap={3}>
                  <Heading level={4}>Owner Notes &amp; Follow-Up Reminder</Heading>
                  <TextArea
                    label="Persistent Notes"
                    value={notesEdit}
                    onChange={setNotesEdit}
                    rows={3}
                    placeholder="Editorial contacts, submission quirks, pricing/fee notes..."
                  />
                  <HStack gap={3} align="end" wrap="wrap">
                    <TextInput
                      label="Follow-Up Reminder Date (YYYY-MM-DD)"
                      value={reminderEdit}
                      onChange={setReminderEdit}
                      placeholder="2026-12-20"
                    />
                    <Button
                      variant="primary"
                      size="sm"
                      isLoading={savingMeta}
                      label="Save Notes & Reminder"
                      onClick={() => void handleSaveMeta()}
                    />
                  </HStack>
                </VStack>
              </Card>

              <Card padding={4} elevation="low">
                <VStack gap={2}>
                  <Heading level={4}>Chronological Domain Timeline</Heading>
                  <Divider />
                  {data.timeline.length === 0 ? (
                    <Text type="supporting" color="secondary">
                      No timeline events logged yet.
                    </Text>
                  ) : (
                    data.timeline.map((ev, idx) => (
                      <Section key={`${ev.type}-${idx}`} variant="muted" padding={3}>
                        <HStack justify="between" align="center" gap={2} wrap="wrap">
                          <VStack gap={0.5}>
                            <HStack gap={1.5} align="center">
                              <Badge variant="neutral" label={ev.type} />
                              <Text type="label">{ev.title}</Text>
                            </HStack>
                            {ev.detail && (
                              <Text type="supporting" color="secondary">
                                {ev.detail}
                              </Text>
                            )}
                          </VStack>
                          <Text type="supporting" color="secondary">
                            {formatTime(ev.ts)}
                          </Text>
                        </HStack>
                      </Section>
                    ))
                  )}
                </VStack>
              </Card>
            </VStack>
          )}
        </VStack>
      )}
    </Sheet>
  );
}
