import { useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Collapsible } from "@astryxdesign/core/Collapsible";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Heading } from "@astryxdesign/core/Heading";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Section } from "@astryxdesign/core/Section";
import { Selector } from "@astryxdesign/core/Selector";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import type { BacklinkActionItem, BacklinkActionPayloadV2 } from "../api/client";
import {
  formatAuthMethodLabel,
  formatMilestoneLabel,
  formatSiteTypeLabel,
} from "../utils/plainLabels";

const SITE_TYPE_OPTIONS = [
  { value: "profile_creation", label: "User or company profile" },
  { value: "profile_backlink", label: "Profile with website link" },
  { value: "directory_listing", label: "Tool directory submission" },
  { value: "contact_form", label: "Resource suggestion or contact form" },
  { value: "social_post", label: "Social feed post (LinkedIn, X, Reddit)" },
  { value: "guest_post", label: "Article or guest post (Dev.to, Hashnode)" },
  { value: "comment_tip", label: "Article comment or tool tip" },
  { value: "package_registry", label: "Package registry listing" },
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
    parts.push(googleEmail ? `Google Sign-In (${googleEmail})` : "Google Sign-In");
  }
  if (methods.includes("email_otp_or_magic_link") || otpBroker.enabled === true) {
    parts.push("Email code");
  }
  if (
    methods.includes("email_password_login") ||
    authPlan.allow_password_signup !== false
  ) {
    parts.push("Password");
  }
  if (parts.length === 0) {
    return "Existing login";
  }
  return parts.join(" / ");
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
  const [showRawJson, setShowRawJson] = useState(false);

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
  const sanitizedTargetUrl = asString(targetAsset.target_url, "");
  const brandName = asString(targetAsset.brand_name, "");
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
    <VStack gap={4}>
      <Section variant="muted" padding={3}>
        <VStack gap={2}>
          <HStack justify="between" align="center" wrap="wrap" gap={2}>
            <Text type="label">Submission Summary</Text>
            {parsedPayload.requires_reciprocal_link && (
              <Badge variant="error" label="Requires backlink swap (blocked)" />
            )}
          </HStack>
          <MetadataList columns={2}>
            <MetadataListItem label="Submission type">
              {formatSiteTypeLabel(siteType)}
            </MetadataListItem>
            <MetadataListItem label="Sign-in plan">{authSummary}</MetadataListItem>
            <MetadataListItem label="Link to promote">
              {sanitizedTargetUrl || "From Brand Kit"}
            </MetadataListItem>
            {toolSlug && <MetadataListItem label="Tool page">{toolSlug}</MetadataListItem>}
          </MetadataList>
        </VStack>
      </Section>

      {(milestoneStages.length > 0 || authMethodUsed || profileUrl || rescuedFromTimeout) && (
        <Section padding={3} variant="muted">
          <VStack gap={2}>
            <Heading level={4}>Progress Saved So Far</Heading>
            <MetadataList columns={2}>
              {authMethodUsed && (
                <MetadataListItem label="Signed in with">
                  {formatAuthMethodLabel(authMethodUsed)}
                </MetadataListItem>
              )}
              {usernameUsed && (
                <MetadataListItem label="Username">{usernameUsed}</MetadataListItem>
              )}
              {profileUrl && (
                <MetadataListItem label="Profile link">{profileUrl}</MetadataListItem>
              )}
              {milestoneStages.length > 0 && (
                <MetadataListItem label="Completed steps">
                  {milestoneStages.map((s) => formatMilestoneLabel(s)).join(", ")}
                </MetadataListItem>
              )}
            </MetadataList>
          </VStack>
        </Section>
      )}

      <HStack justify="between" align="center" wrap="wrap" gap={2}>
        <Heading level={4}>Details the Assistant Will Fill Out</Heading>
        <HStack gap={2} wrap="wrap">
          {onRegeneratePayload && (
            <Button
              variant="secondary"
              size="sm"
              isLoading={isRegenerating}
              isDisabled={isSaving}
              label="Refresh from Brand Kit"
              onClick={() => void onRegeneratePayload(siteType)}
            />
          )}
          {onSavePayload && (
            <Button
              variant="primary"
              size="sm"
              isLoading={isSaving}
              isDisabled={Boolean(parseError) || isRegenerating}
              label="Save Changes"
              onClick={() => void onSavePayload(parsedPayload)}
            />
          )}
        </HStack>
      </HStack>

      {parseError && (
        <Banner
          status="error"
          title="Invalid JSON format"
          description={parseError}
        />
      )}

      <FormLayout direction="vertical">
        <Selector
          label="Submission Type"
          options={SITE_TYPE_OPTIONS}
          value={siteType}
          onChange={(val) => {
            if (!val) return;
            updateDraft((prev) => ({ ...prev, schema_version: 2, site_type: val }));
          }}
        />

        <TextInput
          label="Your Website Page to Link"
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
          label="Brand or Link Name"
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
          label="Account Email for Login / Verification"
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

        <TextInput
          label="One-Line Tagline"
          value={asString(content.tagline)}
          onChange={(val) => updateContentField("tagline", val)}
        />

        <TextArea
          label="Short Summary"
          rows={3}
          value={asString(content.short_bio)}
          onChange={(val) => updateContentField("short_bio", val)}
        />

        <TextArea
          label="Full Description"
          rows={4}
          value={asString(content.long_description)}
          onChange={(val) => updateContentField("long_description", val)}
        />

        <TextArea
          label="Message / Pitch (optional)"
          rows={3}
          value={asString(content.short_pitch)}
          onChange={(val) => updateContentField("short_pitch", val)}
        />

        {hasPostContent && (
          <Section padding={3} variant="muted">
            <VStack gap={3}>
              <VStack gap={1}>
                <Heading level={4}>Post or Article Copy</Heading>
                <Text type="supporting" color="secondary">
                  Exact post text used when publishing to social or article sites.
                </Text>
              </VStack>
              <TextInput
                label="Platform"
                value={asString(postContent.platform, "linkedin")}
                onChange={(val) => updatePostContentField("platform", val)}
              />
              <TextInput
                label="Title"
                value={asString(postContent.title)}
                onChange={(val) => updatePostContentField("title", val || null)}
              />
              <TextArea
                label="Body"
                rows={5}
                value={asString(postContent.body_markdown)}
                onChange={(val) => updatePostContentField("body_markdown", val)}
              />
              <TextInput
                label="Link URL"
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
                label="Hashtags"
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

      <Collapsible
        trigger={<Text type="label">Technical details &amp; raw JSON (for developers)</Text>}
        defaultIsOpen={false}
        isOpen={showRawJson}
        onOpenChange={setShowRawJson}
      >
        <Section variant="muted" padding={3}>
          <VStack gap={3}>
            <MetadataList columns={2}>
              <MetadataListItem label="Action type">{action.action_type}</MetadataListItem>
              <MetadataListItem label="Payload version">v{schemaVersion}</MetadataListItem>
              <MetadataListItem label="Start URL">{startUrl}</MetadataListItem>
              {targetActionUrl && (
                <MetadataListItem label="Target form URL">{targetActionUrl}</MetadataListItem>
              )}
              {rescuedFromTimeout && (
                <MetadataListItem label="Timeout recovery">Yes</MetadataListItem>
              )}
            </MetadataList>
            <TextArea
              label="Assistant Instructions"
              rows={2}
              value={asString(parsedPayload.objective)}
              onChange={(val) =>
                updateDraft((prev) => ({ ...prev, schema_version: 2, objective: val }))
              }
            />
            <TextArea
              label="Raw Payload JSON"
              rows={12}
              value={payloadDraft}
              onChange={(val) => onPayloadDraftChange(val)}
            />
          </VStack>
        </Section>
      </Collapsible>
    </VStack>
  );
}
