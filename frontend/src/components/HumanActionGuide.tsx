import React, { useEffect, useMemo, useState } from "react";
import {
  Ban,
  Bot,
  Check,
  ClipboardCopy,
  ExternalLink,
  Eye,
  EyeOff,
  Globe,
  Hand,
  HelpCircle,
  KeyRound,
  Keyboard,
  Monitor,
  Play,
  RotateCcw,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Collapsible } from "@astryxdesign/core/Collapsible";
import { Divider } from "@astryxdesign/core/Divider";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Link } from "@astryxdesign/core/Link";
import { List, ListItem } from "@astryxdesign/core/List";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, StackItem, VStack } from "@astryxdesign/core/Stack";
import { Step, Stepper } from "@astryxdesign/core/Stepper";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import {
  api,
  BacklinkActionItem,
  BrandKit,
  PortalCredentialItem,
  SharedBrowserContext,
} from "../api/client";
import { buildHumanActionGuide } from "../utils/humanActionPlaybook";
import { formatStatusLabel } from "../utils/plainLabels";

const REL_OPTIONS = [
  { value: "dofollow", label: "Standard link (dofollow)" },
  { value: "nofollow", label: "Tagged link (nofollow)" },
  { value: "canonical", label: "Canonical link" },
  { value: "ugc", label: "Community link (UGC)" },
];

export function HumanActionGuide({
  action,
  targetDomain,
  targetUrl,
  needsHumanReason,
  brandKit,
  session,
  credentials = [],
  mode,
  browserEnabled = true,
  isHumanControl = false,
  isBotControl = false,
  interactiveHandoffAvailable = false,
  interactiveHandoffActive = false,
  busy = false,
  onNotify,
  onOpenLiveBrowser,
  onTakeBrowserControl,
  onInsertTextIntoBrowser,
  onCompleteTabHandoff,
  onResumeAutomation,
  onStartInteractiveChrome,
  onCompleteInteractiveChrome,
  onSubmitManualResult,
  onOmitSite,
  onOpenVaultModal,
  onClearDomainSession,
}: {
  action?: BacklinkActionItem | null;
  targetDomain?: string | null;
  targetUrl?: string | null;
  needsHumanReason?: string | null;
  brandKit?: Partial<BrandKit> | null;
  session?: SharedBrowserContext["session"] | null;
  credentials?: PortalCredentialItem[];
  mode: "drawer" | "live_browser" | "workspace";
  browserEnabled?: boolean;
  isHumanControl?: boolean;
  isBotControl?: boolean;
  interactiveHandoffAvailable?: boolean;
  interactiveHandoffActive?: boolean;
  busy?: boolean;
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onOpenLiveBrowser?: (url: string, actionId?: number) => void;
  onTakeBrowserControl?: () => Promise<void>;
  onInsertTextIntoBrowser?: (text: string, label: string) => void;
  onCompleteTabHandoff?: () => Promise<void>;
  onResumeAutomation?: () => Promise<void>;
  onStartInteractiveChrome?: () => Promise<void>;
  onCompleteInteractiveChrome?: () => Promise<void>;
  onSubmitManualResult?: (data: {
    resultUrl: string;
    relAttribute: string;
    notes: string;
  }) => Promise<void>;
  onOmitSite?: (reason: "ip_blocked" | "broken_site" | "discarded") => Promise<void>;
  onOpenVaultModal?: () => void;
  onClearDomainSession?: (domain: string) => Promise<void>;
}) {
  const plan = useMemo(
    () =>
      buildHumanActionGuide({
        action,
        needsHumanReason,
        targetDomain,
        targetUrl,
        brandKit,
        session,
        credentials,
      }),
    [action, needsHumanReason, targetDomain, targetUrl, brandKit, session, credentials]
  );

  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [revealedPassword, setRevealedPassword] = useState<string | null>(null);
  const [revealingPassword, setRevealingPassword] = useState(false);

  const [showManualForm, setShowManualForm] = useState(false);
  const [manualResultUrl, setManualResultUrl] = useState(
    action?.result_url || action?.target_url || targetUrl || ""
  );
  const [manualRel, setManualRel] = useState(
    action?.rel_attribute && ["dofollow", "nofollow", "canonical", "ugc"].includes(action.rel_attribute)
      ? action.rel_attribute
      : "dofollow"
  );
  const [manualNotes, setManualNotes] = useState("");
  const [submittingManual, setSubmittingManual] = useState(false);

  const [showSkipChoices, setShowSkipChoices] = useState(false);
  const [skipping, setSkipping] = useState(false);

  useEffect(() => {
    setRevealedPassword(null);
    setShowManualForm(false);
    setShowSkipChoices(false);
    setManualResultUrl(action?.result_url || action?.target_url || targetUrl || "");
    setManualRel(
      action?.rel_attribute && ["dofollow", "nofollow", "canonical", "ugc"].includes(action.rel_attribute)
        ? action.rel_attribute
        : "dofollow"
    );
    setManualNotes("");
  }, [action?.id, action?.result_url, action?.target_url, action?.rel_attribute, targetUrl]);

  useEffect(() => {
    if (!revealedPassword) return;
    const timer = window.setTimeout(() => setRevealedPassword(null), 15000);
    return () => window.clearTimeout(timer);
  }, [revealedPassword]);

  const handleCopy = async (id: string, label: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedId(id);
      window.setTimeout(() => {
        setCopiedId((prev) => (prev === id ? null : prev));
      }, 2000);
      onNotify(`Copied ${label}`);
    } catch {
      onNotify(`Could not copy ${label}`, "error");
    }
  };

  const fetchPassword = async (): Promise<string | null> => {
    if (revealedPassword) return revealedPassword;
    setRevealingPassword(true);
    try {
      if (action?.id && action.domain_session?.has_portal_creds) {
        const creds = await api.revealBacklinkCredentials(action.id);
        if (creds.password) {
          setRevealedPassword(creds.password);
          return creds.password;
        }
      }
      const credId = credentials[0]?.id;
      if (credId) {
        const revealed = await api.revealCredential(credId);
        if (revealed.password) {
          setRevealedPassword(revealed.password);
          return revealed.password;
        }
      }
      onNotify("No password is saved for this site (it may use email code or Google login)");
      return null;
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not load saved password", "error");
      return null;
    } finally {
      setRevealingPassword(false);
    }
  };

  const handleCopyPassword = async () => {
    const pw = await fetchPassword();
    if (!pw) return;
    await handleCopy("password", "Password", pw);
  };

  const handleInsertPassword = async () => {
    if (!onInsertTextIntoBrowser) return;
    const pw = await fetchPassword();
    if (!pw) return;
    onInsertTextIntoBrowser(pw, "Password");
  };

  const handleManualSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!onSubmitManualResult) return;
    setSubmittingManual(true);
    try {
      await onSubmitManualResult({
        resultUrl: manualResultUrl.trim(),
        relAttribute: manualRel,
        notes: manualNotes.trim(),
      });
      setShowManualForm(false);
    } finally {
      setSubmittingManual(false);
    }
  };

  const handleSkip = async (reason: "ip_blocked" | "broken_site" | "discarded") => {
    if (!onOmitSite) return;
    setSkipping(true);
    try {
      await onOmitSite(reason);
      setShowSkipChoices(false);
    } finally {
      setSkipping(false);
    }
  };

  const activeStep =
    mode === "live_browser"
      ? isHumanControl
        ? 1
        : 0
      : 0;

  const canResumeAssistant = Boolean(
    onCompleteTabHandoff || onCompleteInteractiveChrome || onResumeAutomation
  );
  const canUseBrowserInsert = Boolean(
    mode === "live_browser" && isHumanControl && onInsertTextIntoBrowser
  );

  const resolvedDomain = targetDomain || action?.target_domain || "";
  const hasSavedSession = Boolean(
    session?.has_storage_state || action?.domain_session?.has_storage_state
  );

  return (
    <VStack gap={4}>
      <Banner
        status={plan.safetyAlert ? "error" : "warning"}
        container="card"
        title={plan.headline}
        description={plan.summary}
      />

      {plan.safetyAlert && (
        <Banner
          status="error"
          container="card"
          title="Please check before continuing"
          description={plan.safetyAlert}
        />
      )}

      {plan.progressSummary && (
        <Section variant="muted" padding={3}>
          <HStack gap={2} align="center">
            <Icon icon={ShieldCheck} size="sm" color="success" />
            <Text type="supporting" color="secondary" textWrap="pretty">
              {plan.progressSummary}
            </Text>
          </HStack>
        </Section>
      )}

      <Stepper
        activeStep={activeStep}
        orientation="vertical"
        density="compact"
        label="Guided human steps"
      >
        <Step
          step={0}
          label="Open the page"
          description={
            mode === "live_browser"
              ? "Make sure you have control of the browser screen."
              : "Open this website in the built-in browser or your own browser tab."
          }
          status={mode === "live_browser" && isHumanControl ? "success" : "accent"}
        >
          <VStack gap={2}>
            {mode === "live_browser" ? (
              !browserEnabled ? (
                <VStack gap={2}>
                  <Text type="supporting" color="secondary" textWrap="pretty">
                    The built-in browser is turned off on this server. Open the site in a normal
                    browser tab on your computer, complete the steps below, then tell OAS you are
                    done.
                  </Text>
                  <HStack gap={2} wrap="wrap">
                    <Link href={plan.openUrl} isExternalLink>
                      Open Website in New Tab
                    </Link>
                  </HStack>
                </VStack>
              ) : isBotControl ? (
                <VStack gap={2}>
                  <Text type="supporting" color="secondary" textWrap="pretty">
                    The automated assistant is currently active in the browser. Pause it to take
                    over.
                  </Text>
                  {onTakeBrowserControl && (
                    <Button
                      variant="primary"
                      size="sm"
                      isLoading={busy}
                      icon={<Icon icon={Hand} size="xsm" />}
                      label="Pause Assistant & Take Control"
                      onClick={() => void onTakeBrowserControl()}
                    />
                  )}
                </VStack>
              ) : !isHumanControl ? (
                <VStack gap={2}>
                  <Text type="supporting" color="secondary" textWrap="pretty">
                    Click below so you can click buttons, solve checks, and type directly on the
                    browser screen.
                  </Text>
                  <HStack gap={2} wrap="wrap" align="center">
                    {onTakeBrowserControl && (
                      <Button
                        variant="primary"
                        size="sm"
                        isLoading={busy}
                        icon={<Icon icon={Hand} size="xsm" />}
                        label="Take Control of Browser"
                        onClick={() => void onTakeBrowserControl()}
                      />
                    )}
                    <Link href={plan.openUrl} isExternalLink>
                      Open in External Tab
                    </Link>
                  </HStack>
                </VStack>
              ) : (
                <HStack gap={2} align="center" wrap="wrap">
                  <Badge variant="success" label="You have control" />
                  <Link href={plan.openUrl} isExternalLink>
                    Open in External Tab
                  </Link>
                </HStack>
              )
            ) : (
              <VStack gap={2}>
                <Text type="supporting" color="secondary" wordBreak="break-word">
                  Page: {plan.openUrl}
                </Text>
                <HStack gap={2} wrap="wrap" align="center">
                  {onOpenLiveBrowser && browserEnabled && (
                    <Button
                      type="button"
                      variant="primary"
                      size="sm"
                      isDisabled={busy}
                      icon={<Icon icon={Monitor} size="xsm" />}
                      label="Open Guided Live Browser"
                      onClick={() => onOpenLiveBrowser(plan.openUrl, action?.id)}
                    />
                  )}
                  <Link href={plan.openUrl} isExternalLink>
                    <HStack gap={1} align="center">
                      <Icon icon={ExternalLink} size="xsm" />
                      <Text type="label">Open in Your Browser</Text>
                    </HStack>
                  </Link>
                  {interactiveHandoffAvailable && onStartInteractiveChrome && (
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      isDisabled={busy}
                      icon={<Icon icon={Globe} size="xsm" />}
                      label={
                        interactiveHandoffActive
                          ? "Local Chrome Is Open"
                          : "Open Local Chrome Window"
                      }
                      onClick={() => void onStartInteractiveChrome()}
                    />
                  )}
                </HStack>
              </VStack>
            )}
          </VStack>
        </Step>

        <Step
          step={1}
          label="Follow these steps on the website"
          description="Use the quick buttons below if a form asks for your email, URL, or description."
        >
          <VStack gap={3}>
            <List listStyle="decimal" density="compact" hasDividers edge="flush">
              {plan.steps.map((step, idx) => (
                <ListItem
                  key={idx}
                  label={step.title}
                  description={
                    <VStack gap={0.5}>
                      <Text type="supporting" color="secondary" textWrap="pretty">
                        {step.detail}
                      </Text>
                      {step.tip && (
                        <Text type="supporting" color="accent" textWrap="pretty">
                          Tip: {step.tip}
                        </Text>
                      )}
                    </VStack>
                  }
                />
              ))}
            </List>

            {(plan.copyFields.length > 0 || plan.hasSavedPassword) && (
              <Section variant="muted" padding={3}>
                <VStack gap={2}>
                  <HStack justify="between" align="center" wrap="wrap" gap={2}>
                    <Heading level={4}>Details ready to copy or paste</Heading>
                    {canUseBrowserInsert && (
                      <Text type="supporting" color="secondary">
                        Click a field on the page first, then click Type
                      </Text>
                    )}
                  </HStack>
                  <Divider />
                  <VStack gap={2}>
                    {plan.hasSavedPassword && (
                      <HStack justify="between" align="center" gap={2} wrap="wrap">
                        <VStack gap={0}>
                          <Text type="label">Saved Portal Password</Text>
                          <Text type="supporting" color="secondary">
                            {revealedPassword ? revealedPassword : "Hidden for security"}
                          </Text>
                        </VStack>
                        <HStack gap={1.5} align="center">
                          {canUseBrowserInsert && (
                            <Button
                              type="button"
                              variant="secondary"
                              size="sm"
                              isLoading={revealingPassword}
                              icon={<Icon icon={Keyboard} size="xsm" />}
                              label="Type Password"
                              onClick={() => void handleInsertPassword()}
                            />
                          )}
                          <Button
                            type="button"
                            variant="secondary"
                            size="sm"
                            isLoading={revealingPassword}
                            icon={
                              <Icon
                                icon={revealedPassword ? EyeOff : Eye}
                                size="xsm"
                              />
                            }
                            label={
                              revealedPassword
                                ? "Hide"
                                : copiedId === "password"
                                ? "Copied"
                                : "Reveal & Copy"
                            }
                            onClick={() =>
                              revealedPassword
                                ? setRevealedPassword(null)
                                : void handleCopyPassword()
                            }
                          />
                        </HStack>
                      </HStack>
                    )}

                    {plan.copyFields.map((field) => (
                      <HStack key={field.id} justify="between" align="start" gap={2} wrap="wrap">
                        <StackItem size="fill">
                          <VStack gap={0}>
                            <Text type="label">{field.label}</Text>
                            <Text
                              type="supporting"
                              color="secondary"
                              maxLines={field.isLong ? 2 : 1}
                              wordBreak="break-word"
                            >
                              {field.value}
                            </Text>
                          </VStack>
                        </StackItem>
                        <HStack gap={1.5} align="center">
                          {canUseBrowserInsert && (
                            <Button
                              type="button"
                              variant="secondary"
                              size="sm"
                              icon={<Icon icon={Keyboard} size="xsm" />}
                              label="Type"
                              onClick={() => onInsertTextIntoBrowser?.(field.value, field.label)}
                            />
                          )}
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            icon={
                              <Icon
                                icon={copiedId === field.id ? Check : ClipboardCopy}
                                size="xsm"
                              />
                            }
                            label={copiedId === field.id ? "Copied" : "Copy"}
                            onClick={() => void handleCopy(field.id, field.label, field.value)}
                          />
                        </HStack>
                      </HStack>
                    ))}
                  </VStack>
                </VStack>
              </Section>
            )}

            {mode === "live_browser" && isHumanControl && onOpenVaultModal && (
              <HStack justify="start">
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  icon={<Icon icon={KeyRound} size="xsm" />}
                  label="Save This Login for Future Visits"
                  onClick={onOpenVaultModal}
                />
              </HStack>
            )}
          </VStack>
        </Step>

        <Step
          step={2}
          label="Tell OAS what happened"
          description="Pick one option below after you finish on the website."
        >
          <VStack gap={3}>
            <HStack gap={2} wrap="wrap">
              {canResumeAssistant && (
                <Button
                  type="button"
                  variant={plan.recommendedOutcome === "resume_bot" ? "primary" : "secondary"}
                  size="sm"
                  isLoading={busy}
                  icon={<Icon icon={Bot} size="xsm" />}
                  label={
                    interactiveHandoffActive
                      ? "Save Session & Let Assistant Continue"
                      : "I finished signing in — let assistant continue"
                  }
                  onClick={() => {
                    if (onCompleteTabHandoff) {
                      void onCompleteTabHandoff();
                    } else if (interactiveHandoffActive && onCompleteInteractiveChrome) {
                      void onCompleteInteractiveChrome();
                    } else if (onResumeAutomation) {
                      void onResumeAutomation();
                    }
                  }}
                />
              )}

              {onSubmitManualResult && (
                <Button
                  type="button"
                  variant={
                    plan.recommendedOutcome === "submit_manual" || !canResumeAssistant
                      ? "primary"
                      : "secondary"
                  }
                  size="sm"
                  isDisabled={busy}
                  icon={<Icon icon={Check} size="xsm" />}
                  label="I submitted it myself — save my link"
                  onClick={() => {
                    setShowManualForm((v) => !v);
                    setShowSkipChoices(false);
                  }}
                />
              )}

              {onOmitSite && (
                <Button
                  type="button"
                  variant={plan.recommendedOutcome === "skip_site" ? "destructive" : "ghost"}
                  size="sm"
                  isDisabled={busy}
                  icon={<Icon icon={Ban} size="xsm" />}
                  label="Skip or block this site"
                  onClick={() => {
                    setShowSkipChoices((v) => !v);
                    setShowManualForm(false);
                  }}
                />
              )}
            </HStack>

            {showManualForm && onSubmitManualResult && (
              <Section variant="muted" padding={3}>
                <form onSubmit={(e) => void handleManualSubmit(e)}>
                  <VStack gap={3}>
                    <Heading level={4}>Save your submitted link</Heading>
                    <FormLayout>
                      <TextInput
                        label="Link where your site or profile appears"
                        description="Paste the public webpage address if you have it, or leave the site URL."
                        type="url"
                        value={manualResultUrl}
                        onChange={setManualResultUrl}
                      />
                      <TextInput
                        label="Note for your records (optional)"
                        placeholder="e.g. Submitted directory form, waiting for review"
                        value={manualNotes}
                        onChange={setManualNotes}
                      />
                      <Collapsible trigger="Advanced: Link tag type (optional)" defaultIsOpen={false}>
                        <Selector
                          label="Link tag type"
                          options={REL_OPTIONS}
                          value={manualRel}
                          onChange={setManualRel}
                        />
                      </Collapsible>
                    </FormLayout>
                    <HStack justify="end" gap={2}>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        label="Cancel"
                        onClick={() => setShowManualForm(false)}
                      />
                      <Button
                        type="submit"
                        variant="primary"
                        size="sm"
                        isLoading={submittingManual}
                        icon={<Icon icon={Play} size="xsm" />}
                        label="Save Submitted Link"
                      />
                    </HStack>
                  </VStack>
                </form>
              </Section>
            )}

            {showSkipChoices && onOmitSite && (
              <Section variant="muted" padding={3}>
                <VStack gap={2}>
                  <Heading level={4}>Why should OAS skip {resolvedDomain || "this website"}?</Heading>
                  <Text type="supporting" color="secondary">
                    Blocked sites are moved out of your queue so automation does not keep retrying
                    them.
                  </Text>
                  <HStack gap={2} wrap="wrap">
                    <Button
                      type="button"
                      variant="destructive"
                      size="sm"
                      isLoading={skipping}
                      label="Site blocked my access"
                      onClick={() => void handleSkip("ip_blocked")}
                    />
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      isLoading={skipping}
                      label="Site looks broken"
                      onClick={() => void handleSkip("broken_site")}
                    />
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      isLoading={skipping}
                      label="Not a good fit — skip"
                      onClick={() => void handleSkip("discarded")}
                    />
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      label="Cancel"
                      onClick={() => setShowSkipChoices(false)}
                    />
                  </HStack>
                </VStack>
              </Section>
            )}
          </VStack>
        </Step>
      </Stepper>

      <Divider />

      <VStack gap={2}>
        <Collapsible
          trigger={
            <HStack gap={1.5} align="center">
              <Icon icon={HelpCircle} size="xsm" />
              <Text type="label">Troubleshooting &amp; quick tips</Text>
            </HStack>
          }
          defaultIsOpen={false}
        >
          <Section variant="muted" padding={3}>
            <List density="compact" hasDividers edge="flush">
              <ListItem
                label="Typing on your keyboard does not appear in the page?"
                description={
                  <Text type="supporting" color="secondary" textWrap="pretty">
                    Click once inside the webpage input field on the left, then use the Type button
                    next to any field above.
                  </Text>
                }
              />
              <ListItem
                label="Asked for an email confirmation code?"
                description={
                  <Text type="supporting" color="secondary" textWrap="pretty">
                    Check the Inbox tab in OAS or open your outreach email account, then paste the
                    code into the webpage.
                  </Text>
                }
              />
              <ListItem
                label="Page refuses to load or shows a security block?"
                description={
                  <Text type="supporting" color="secondary" textWrap="pretty">
                    Choose Skip or block this site above so OAS cancels pending retries on this
                    domain.
                  </Text>
                }
              />
            </List>
          </Section>
        </Collapsible>

        <Collapsible
          trigger={<Text type="label">Technical details (for developers)</Text>}
          defaultIsOpen={false}
        >
          <Section variant="muted" padding={3}>
            <VStack gap={3}>
              <MetadataList columns={2}>
                {action && <MetadataListItem label="Action ID">#{action.id}</MetadataListItem>}
                <MetadataListItem label="Pause reason code">{plan.reasonCode}</MetadataListItem>
                <MetadataListItem label="Submission type">{plan.siteTypeLabel}</MetadataListItem>
                {action && (
                  <MetadataListItem label="Current status">
                    {formatStatusLabel(action.status)}
                  </MetadataListItem>
                )}
                <MetadataListItem label="Saved session">
                  {hasSavedSession ? "Cookies saved" : "None"}
                </MetadataListItem>
                {action && (
                  <MetadataListItem label="OTP checks used">
                    {action.otp_attempts_used ?? 0}
                  </MetadataListItem>
                )}
              </MetadataList>

              {action?.judgement?.failure_reason && (
                <Text type="supporting" color="secondary" wordBreak="break-word">
                  Last runner note: {action.judgement.failure_reason}
                </Text>
              )}

              {hasSavedSession && resolvedDomain && onClearDomainSession && (
                <HStack justify="start">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    icon={<Icon icon={Trash2} size="xsm" />}
                    label="Clear Saved Site Cookies"
                    onClick={() => void onClearDomainSession(resolvedDomain)}
                  />
                </HStack>
              )}

              {action && onResumeAutomation && (
                <HStack justify="start">
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    icon={<Icon icon={RotateCcw} size="xsm" />}
                    label="Force Retry Assistant Without Session Changes"
                    onClick={() => void onResumeAutomation()}
                  />
                </HStack>
              )}
            </VStack>
          </Section>
        </Collapsible>
      </VStack>
    </VStack>
  );
}
