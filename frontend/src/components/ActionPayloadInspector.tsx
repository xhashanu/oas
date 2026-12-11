import { useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Heading } from "@astryxdesign/core/Heading";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import type { BacklinkActionItem, BacklinkActionPayloadV2 } from "../api/client";

const SITE_TYPE_OPTIONS = [
  { value: "profile_creation", label: "profile_creation · User/Company Profile" },
  { value: "profile_backlink", label: "profile_backlink · Profile with Website/Bio Link" },
  { value: "directory_listing", label: "directory_listing · Tool Directory Submission" },
  { value: "contact_form", label: "contact_form · Resource Suggestion / Contact Form" },
  { value: "social_post", label: "social_post · Social Feed Post (LinkedIn / X / Reddit)" },
  { value: "guest_post", label: "guest_post · Article / Guest Post (Dev.to / Hashnode)" },
  { value: "comment_tip", label: "comment_tip · Article Comment / Tool Tip" },
  { value: "package_registry", label: "package_registry · Package Registry Publisher" },
];

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function asString(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string" && item.trim().length > 0);
}

function summarizeAuthPlan(payload: BacklinkActionPayloadV2): string {
  const authPlan = asRecord(payload.auth_plan);
  const methods = asStringList(authPlan.preferred_methods);
  const googleEmail = asString(authPlan.google_sso_email).trim();
  const otpBroker = asRecord(authPlan.otp_broker);
  const parts: string[] = [];

  if (methods.includes("google_sso") || googleEmail) {
    parts.push(googleEmail ? `Google SSO: ${googleEmail}` : "Google SSO");
  }
  if (methods.includes("email_otp_or_magic_link") || otpBroker.enabled === true) {
    parts.push("OTP");
  }
  if (
    methods.includes("email_password_login") ||
    authPlan.allow_password_signup !== false
  ) {
    parts.push("Password");
  }
  if (parts.length === 0) {
    return "Existing Session";
  }
  return parts.join(" / ");
}

function stageBadgeVariant(stage: string): "success" | "info" | "warning" | "neutral" {
  if (stage === "completed" || stage === "profile_saved" || stage === "submitted") {
    return "success";
  }
  if (stage === "logged_in" || stage === "account_registered" || stage === "otp_verified") {
    return "info";
  }
  if (stage.startsWith("needs_")) {
    return "warning";
  }
  return "neutral";
}

export function ActionPayloadInspector({
  action,
  payloadDraft,
  onPayloadDraftChange,
  onSavePayload,
  onRegeneratePayload,
  isSaving = false,
  isRegenerating = false,
}: {
  action: BacklinkActionItem;
  payloadDraft: string;
  onPayloadDraftChange: (value: string) => void;
  onSavePayload?: (parsedPayload: Record<string, unknown>) => Promise<void>;
  onRegeneratePayload?: (siteType?: string) => Promise<void>;
  isSaving?: boolean;
  isRegenerating?: boolean;
}) {
  const [viewMode, setViewMode] = useState<"structured" | "json">("structured");

  const { parsedPayload, parseError } = useMemo(() => {
    try {
      const parsed = JSON.parse(payloadDraft || "{}") as unknown;
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        return {
          parsedPayload: asRecord(action.payload) as BacklinkActionPayloadV2,
          parseError: "Payload must be a JSON object.",
        };
      }
      return {
        parsedPayload: parsed as BacklinkActionPayloadV2,
        parseError: null as string | null,
      };
    } catch (err) {
      return {
        parsedPayload: asRecord(action.payload) as BacklinkActionPayloadV2,
        parseError: err instanceof Error ? err.message : "Invalid JSON syntax.",
      };
    }
  }, [action.payload, payloadDraft]);

  const authSummary = summarizeAuthPlan(parsedPayload);
  const siteType = asString(parsedPayload.site_type, "directory_listing");
  const schemaVersion = typeof parsedPayload.schema_version === "number" ? parsedPayload.schema_version : 1;

  const targetAsset = asRecord(parsedPayload.target_asset);
  const sanitizedTargetUrl = asString(targetAsset.target_url, "https://toolbox24.org");
  const brandName = asString(targetAsset.brand_name, "Toolbox24");
  const anchorText = asString(targetAsset.anchor_text, brandName);
  const toolSlug = asString(targetAsset.tool_slug);

  const authPlan = asRecord(parsedPayload.auth_plan);
  const googleSsoEmail = asString(authPlan.google_sso_email);
  const entryUrls = asRecord(parsedPayload.entry_urls);
  const startUrl = asString(entryUrls.start_url, action.target_url);
  const targetActionUrl = asString(entryUrls.target_action_url);

  const content = asRecord(parsedPayload.content);
  const postContent = asRecord(content.post_content);
  const hasPostContent =
    siteType === "social_post" ||
    siteType === "guest_post" ||
    Object.keys(postContent).length > 0;

  const milestones = Array.isArray(parsedPayload.milestones)
    ? parsedPayload.milestones.filter(
        (m): m is Record<string, unknown> => Boolean(m && typeof m === "object" && !Array.isArray(m))
      )
    : [];
  const milestoneStages = useMemo(() => {
    const seen = new Set<string>();
    for (const item of milestones) {
      const stage = asString(item.stage).trim();
      if (stage) seen.add(stage);
    }
    const lastStage = asString(parsedPayload.last_stage).trim();
    if (lastStage) seen.add(lastStage);
    return Array.from(seen);
  }, [milestones, parsedPayload.last_stage]);

  const rescuedFromTimeout = Boolean(parsedPayload.rescued_from_timeout);
  const authMethodUsed = asString(parsedPayload.auth_method_used);
  const usernameUsed = asString(parsedPayload.username_used);
  const profileUrl = asString(parsedPayload.profile_url);

  const updateDraft = (updater: (prev: Record<string, unknown>) => Record<string, unknown>) => {
    const next = updater({ ...parsedPayload });
    onPayloadDraftChange(JSON.stringify(next, null, 2));
  };

  const updateContentField = (field: string, value: string) => {
    updateDraft((prev) => ({
      ...prev,
      schema_version: 2,
      content: {
        ...asRecord(prev.content),
        [field]: value,
      },
    }));
  };

  const updatePostContentField = (field: string, value: unknown) => {
    updateDraft((prev) => {
      const prevContent = asRecord(prev.content);
      const prevPost = asRecord(prevContent.post_content);
      return {
        ...prev,
        schema_version: 2,
        content: {
          ...prevContent,
          post_content: {
            platform: "linkedin",
            cta_url: sanitizedTargetUrl,
            ...prevPost,
            [field]: value,
          },
        },
      };
    });
  };

  return (
    <VStack gap={3}>
      <HStack gap={1.5} wrap="wrap" align="center">
        <Badge
          variant={parsedPayload.requires_reciprocal_link ? "error" : "success"}
          label={
            parsedPayload.requires_reciprocal_link
              ? "Reciprocal Link Required (Blocked)"
              : "No Reciprocal Trap"
          }
        />
        <Badge variant="neutral" label={`Action: ${action.action_type}`} />
        <Badge variant="purple" label={`site_type: ${siteType}`} />
        <Badge variant="info" label={`Auth: ${authSummary}`} />
        <Badge variant="teal" label={`Target: ${sanitizedTargetUrl}`} />
        {toolSlug && <Badge variant="neutral" label={`Slug: ${toolSlug}`} />}
        <Badge variant="neutral" label={`Schema v${schemaVersion}`} />
        {rescuedFromTimeout && (
          <Badge variant="warning" label="rescued_from_timeout" />
        )}
        {milestoneStages.map((stage) => (
          <Badge
            key={`milestone-${stage}`}
            variant={stageBadgeVariant(stage)}
            label={stage}
          />
        ))}
      </HStack>

      {(milestoneStages.length > 0 || authMethodUsed || profileUrl || rescuedFromTimeout) && (
        <Section padding={3} variant="muted">
          <VStack gap={2}>
            <Heading level={4}>Milestones Captured</Heading>
            <Text type="supporting" color="secondary">
              Deterministic progress checkpoints persisted from the browser runner.
            </Text>
            <Card padding={3} elevation="none">
              <MetadataList columns={2}>
                {authMethodUsed && (
                  <MetadataListItem label="Auth Method Used">{authMethodUsed}</MetadataListItem>
                )}
                {usernameUsed && (
                  <MetadataListItem label="Username Used">{usernameUsed}</MetadataListItem>
                )}
                {profileUrl && (
                  <MetadataListItem label="Captured Profile URL">{profileUrl}</MetadataListItem>
                )}
                {asString(parsedPayload.last_stage) && (
                  <MetadataListItem label="Last Stage">
                    {asString(parsedPayload.last_stage)}
                  </MetadataListItem>
                )}
                <MetadataListItem label="Entry Start URL">{startUrl}</MetadataListItem>
                {targetActionUrl && (
                  <MetadataListItem label="Target Action URL">{targetActionUrl}</MetadataListItem>
                )}
              </MetadataList>
              {milestones.length > 0 && (
                <VStack gap={1}>
                  <Text type="supporting" color="secondary">
                    {milestones
                      .slice(-4)
                      .map((m) => {
                        const stage = asString(m.stage, "event");
                        const url = asString(m.result_url || m.profile_url);
                        return url ? `${stage} (${url})` : stage;
                      })
                      .join(" → ")}
                  </Text>
                </VStack>
              )}
            </Card>
          </VStack>
        </Section>
      )}

      <HStack justify="between" align="center" wrap="wrap" gap={2}>
        <TabList
          value={viewMode}
          onChange={(val) => setViewMode(val as "structured" | "json")}
          hasDivider
        >
          <Tab value="structured" label="Structured V2 Editor" />
          <Tab value="json" label="Raw Payload JSON" />
        </TabList>

        <HStack gap={2} wrap="wrap">
          {onRegeneratePayload && (
            <Button
              variant="secondary"
              size="sm"
              isLoading={isRegenerating}
              isDisabled={isSaving}
              label="Generate Fresh v2 Payload"
              onClick={() => void onRegeneratePayload(siteType)}
            />
          )}
          {onSavePayload && (
            <Button
              variant="primary"
              size="sm"
              isLoading={isSaving}
              isDisabled={Boolean(parseError) || isRegenerating}
              label="Save Payload"
              onClick={() => void onSavePayload(parsedPayload)}
            />
          )}
        </HStack>
      </HStack>

      {parseError && (
        <Banner
          status="error"
          title="Invalid Payload JSON"
          description={parseError}
        />
      )}

      {viewMode === "structured" && (
        <FormLayout direction="vertical">
          <Selector
            label="Playbook site_type"
            options={SITE_TYPE_OPTIONS}
            value={siteType}
            onChange={(val) => {
              if (!val) return;
              updateDraft((prev) => ({ ...prev, schema_version: 2, site_type: val }));
            }}
          />

          <TextInput
            label="Sanitized Target URL (placed as backlink)"
            type="url"
            value={sanitizedTargetUrl}
            onChange={(val) =>
              updateDraft((prev) => ({
                ...prev,
                schema_version: 2,
                target_asset: {
                  ...asRecord(prev.target_asset),
                  target_url: val,
                },
              }))
            }
          />

          <TextInput
            label="Anchor / Brand Name"
            value={anchorText}
            onChange={(val) =>
              updateDraft((prev) => ({
                ...prev,
                schema_version: 2,
                target_asset: {
                  ...asRecord(prev.target_asset),
                  anchor_text: val,
                },
              }))
            }
          />

          <TextInput
            label="Google SSO / Account Email"
            type="email"
            value={googleSsoEmail}
            onChange={(val) =>
              updateDraft((prev) => {
                const prevAuth = asRecord(prev.auth_plan);
                const prevIdent = asRecord(prevAuth.account_identity);
                const prevOtp = asRecord(prevAuth.otp_broker);
                return {
                  ...prev,
                  schema_version: 2,
                  auth_plan: {
                    ...prevAuth,
                    google_sso_email: val || null,
                    account_identity: {
                      ...prevIdent,
                      email: val || asString(prevIdent.email),
                    },
                    otp_broker: {
                      ...prevOtp,
                      mailbox: val || asString(prevOtp.mailbox),
                    },
                  },
                };
              })
            }
          />

          <TextArea
            label="Browser Objective"
            rows={2}
            value={asString(parsedPayload.objective)}
            onChange={(val) =>
              updateDraft((prev) => ({ ...prev, schema_version: 2, objective: val }))
            }
          />

          <TextInput
            label="Tagline"
            value={asString(content.tagline)}
            onChange={(val) => updateContentField("tagline", val)}
          />

          <TextArea
            label="Short Bio / Summary Copy"
            rows={3}
            value={asString(content.short_bio)}
            onChange={(val) => updateContentField("short_bio", val)}
          />

          <TextArea
            label="Long Description"
            rows={4}
            value={asString(content.long_description)}
            onChange={(val) => updateContentField("long_description", val)}
          />

          <TextArea
            label="Outreach / Resource Pitch (optional)"
            rows={3}
            value={asString(content.short_pitch)}
            onChange={(val) => updateContentField("short_pitch", val)}
          />

          {hasPostContent && (
            <Section padding={3} variant="muted">
              <VStack gap={3}>
                <VStack gap={1}>
                  <Heading level={4}>Social / Guest Post Copy</Heading>
                  <Text type="supporting" color="secondary">
                    Explicitly injected into the composer so the browser agent never fabricates copy.
                  </Text>
                </VStack>
                <TextInput
                  label="Post Platform"
                  value={asString(postContent.platform, "linkedin")}
                  onChange={(val) => updatePostContentField("platform", val)}
                />
                <TextInput
                  label="Post / Article Title"
                  value={asString(postContent.title)}
                  onChange={(val) => updatePostContentField("title", val || null)}
                />
                <TextArea
                  label="Body Markdown"
                  rows={5}
                  value={asString(postContent.body_markdown)}
                  onChange={(val) => updatePostContentField("body_markdown", val)}
                />
                <TextInput
                  label="CTA URL"
                  type="url"
                  value={asString(postContent.cta_url, sanitizedTargetUrl)}
                  onChange={(val) => updatePostContentField("cta_url", val || null)}
                />
                <TextInput
                  label="Canonical URL (optional)"
                  type="url"
                  value={asString(postContent.canonical_url)}
                  onChange={(val) => updatePostContentField("canonical_url", val || null)}
                />
                <TextInput
                  label="Hashtags (space or comma separated)"
                  value={asStringList(postContent.hashtags).join(" ")}
                  onChange={(val) =>
                    updatePostContentField(
                      "hashtags",
                      val
                        .split(/[\s,]+/)
                        .map((item) => item.trim())
                        .filter(Boolean)
                    )
                  }
                />
              </VStack>
            </Section>
          )}
        </FormLayout>
      )}

      {viewMode === "json" && (
        <TextArea
          label="Editable Action Payload (JSON)"
          rows={16}
          value={payloadDraft}
          onChange={(val) => onPayloadDraftChange(val)}
        />
      )}
    </VStack>
  );
}
