import { useEffect, useRef, useState } from "react";
import { ImagePlus, Palette, Upload } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Section } from "@astryxdesign/core/Section";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import { api, BrandKit, SyncStatusResponse } from "../../api/client";
import { LoadingState } from "../ui";

export function BrandKitTile({
  siteProfile,
  onNotify,
  onSaved,
}: {
  siteProfile?: SyncStatusResponse["site_profile"];
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onSaved?: () => void;
}) {
  const [kit, setKit] = useState<BrandKit | null>(null);
  const [categoriesInput, setCategoriesInput] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState<"logo" | "screenshot" | null>(null);
  const [logoBlobUrl, setLogoBlobUrl] = useState<string | null>(null);
  const logoInputRef = useRef<HTMLInputElement | null>(null);
  const shotInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    api
      .getBrandKit()
      .then((res) => {
        if (!active) return;
        setKit(res);
        setCategoriesInput((res.categories ?? []).join(", "));
      })
      .catch((err) => {
        if (!active) return;
        onNotify(err instanceof Error ? err.message : "Failed to load brand kit", "error");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [onNotify]);

  useEffect(() => {
    let revoked = false;
    let currentUrl: string | null = null;
    if (!kit?.logo_asset) {
      setLogoBlobUrl(null);
      return;
    }
    api
      .fetchBrandKitAssetBlobUrl(kit.logo_asset)
      .then((blobUrl) => {
        if (revoked) {
          URL.revokeObjectURL(blobUrl);
          return;
        }
        currentUrl = blobUrl;
        setLogoBlobUrl(blobUrl);
      })
      .catch(() => {
        if (!revoked) setLogoBlobUrl(null);
      });
    return () => {
      revoked = true;
      if (currentUrl) URL.revokeObjectURL(currentUrl);
    };
  }, [kit?.logo_asset]);

  const handleSave = async () => {
    if (!kit) return;
    setSaving(true);
    try {
      const categories = categoriesInput
        .split(",")
        .map((c) => c.trim())
        .filter(Boolean);
      const updated = await api.updateBrandKit({ ...kit, categories });
      setKit(updated);
      onNotify("Brand kit saved cleanly");
      onSaved?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to save brand kit", "error");
    } finally {
      setSaving(false);
    }
  };

  const handleAssetUpload = async (kind: "logo" | "screenshot", file: File | undefined) => {
    if (!file) return;
    setUploading(kind);
    try {
      const res = await api.uploadBrandKitAsset(kind, file);
      setKit(res.brand_kit);
      onNotify(`Uploaded ${kind}: ${res.filename}`);
      onSaved?.();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : `Failed to upload ${kind}`, "error");
    } finally {
      setUploading(null);
    }
  };

  return (
    <VStack gap={5}>
      {/* Brand Kit Editor Card */}
      <Card padding={5} elevation="low">
        <VStack gap={4}>
          <HStack justify="between" align="center" wrap="wrap" gap={2}>
            <HStack gap={2} align="center">
              <Icon icon={Palette} size="sm" />
              <VStack gap={0.5}>
                <Heading level={3}>Backlink Brand Kit</Heading>
                <Text type="supporting" color="secondary">
                  Reusable copy, categories, social handles, and assets injected into directory and profile submissions
                </Text>
              </VStack>
            </HStack>
            <Button
              variant="primary"
              size="sm"
              isLoading={saving}
              isDisabled={saving || !kit}
              label={saving ? "Saving..." : "Save Brand Kit"}
              onClick={() => void handleSave()}
            />
          </HStack>
          <Divider />

          {loading || !kit ? (
            <LoadingState text="Loading brand kit..." />
          ) : (
            <VStack gap={4}>
              <FormLayout>
                <Grid columns={{ minWidth: 240, max: 2 }} gap={3}>
                  <TextInput
                    label="Site / Brand Name"
                    isRequired
                    value={kit.site_name}
                    onChange={(val) => setKit({ ...kit, site_name: val })}
                  />
                  <TextInput
                    label="Canonical Site URL"
                    isRequired
                    type="url"
                    value={kit.site_url}
                    onChange={(val) => setKit({ ...kit, site_url: val })}
                  />
                  <TextInput
                    label="Brand Handle / Username"
                    value={kit.handle ?? ""}
                    onChange={(val) => setKit({ ...kit, handle: val })}
                  />
                  <TextInput
                    label="Pricing Model (e.g. Free, Freemium)"
                    value={kit.pricing_model ?? ""}
                    onChange={(val) => setKit({ ...kit, pricing_model: val })}
                  />
                  <TextInput
                    label="Location / HQ"
                    value={kit.location ?? ""}
                    onChange={(val) => setKit({ ...kit, location: val })}
                  />
                  <TextInput
                    label="Categories / Tags (comma-separated)"
                    value={categoriesInput}
                    onChange={setCategoriesInput}
                  />
                </Grid>

                <TextInput
                  label="One-Line Tagline (max 120 chars)"
                  value={kit.tagline}
                  onChange={(val) => setKit({ ...kit, tagline: val })}
                />

                <TextArea
                  label="Short Description (100-150w directories)"
                  rows={3}
                  value={kit.short_description}
                  onChange={(val) => setKit({ ...kit, short_description: val })}
                />

                <TextArea
                  label="Long Description (300+w launchpads & PR profiles)"
                  rows={4}
                  value={kit.long_description}
                  onChange={(val) => setKit({ ...kit, long_description: val })}
                />

                <Grid columns={{ minWidth: 240, max: 2 }} gap={3}>
                  <TextInput
                    label="Founder / Sender Name"
                    value={kit.founder_name}
                    onChange={(val) => setKit({ ...kit, founder_name: val })}
                  />
                  <TextInput
                    label="Support / Outreach Email"
                    type="email"
                    value={kit.support_email}
                    onChange={(val) => setKit({ ...kit, support_email: val })}
                  />
                </Grid>

                <TextArea
                  label="Founder / Profile Bio"
                  rows={2}
                  value={kit.founder_bio ?? ""}
                  onChange={(val) => setKit({ ...kit, founder_bio: val })}
                />

                <Grid columns={{ minWidth: 200, max: 3 }} gap={3}>
                  <TextInput
                    label="GitHub URL"
                    value={kit.github_url}
                    onChange={(val) => setKit({ ...kit, github_url: val })}
                  />
                  <TextInput
                    label="X / Twitter URL"
                    value={kit.twitter_url}
                    onChange={(val) => setKit({ ...kit, twitter_url: val })}
                  />
                  <TextInput
                    label="LinkedIn URL"
                    value={kit.linkedin_url ?? ""}
                    onChange={(val) => setKit({ ...kit, linkedin_url: val })}
                  />
                  <TextInput
                    label="YouTube URL"
                    value={kit.youtube_url ?? ""}
                    onChange={(val) => setKit({ ...kit, youtube_url: val })}
                  />
                  <TextInput
                    label="Discord / Community URL"
                    value={kit.discord_url ?? ""}
                    onChange={(val) => setKit({ ...kit, discord_url: val })}
                  />
                </Grid>
              </FormLayout>

              <Divider />

              <Section variant="muted" padding={4}>
                <VStack gap={3}>
                  <Heading level={4}>Logo &amp; Directory Screenshots (data/brand_kit/assets)</Heading>
                  <HStack gap={3} align="center" wrap="wrap">
                    {logoBlobUrl ? (
                      <img
                        src={logoBlobUrl}
                        alt="Brand logo preview"
                        className="h-14 w-14 rounded border object-contain"
                      />
                    ) : (
                      <Badge variant="neutral" label="No logo uploaded" />
                    )}
                    <input
                      ref={logoInputRef}
                      type="file"
                      accept=".png,.jpg,.jpeg,.webp,.svg"
                      className="hidden"
                      onChange={(e) => void handleAssetUpload("logo", e.target.files?.[0])}
                    />
                    <Button
                      variant="secondary"
                      size="sm"
                      isLoading={uploading === "logo"}
                      icon={<Icon icon={Upload} size="xsm" />}
                      label="Upload 512x512 Logo"
                      onClick={() => logoInputRef.current?.click()}
                    />

                    <input
                      ref={shotInputRef}
                      type="file"
                      accept=".png,.jpg,.jpeg,.webp,.svg"
                      className="hidden"
                      onChange={(e) => void handleAssetUpload("screenshot", e.target.files?.[0])}
                    />
                    <Button
                      variant="secondary"
                      size="sm"
                      isLoading={uploading === "screenshot"}
                      icon={<Icon icon={ImagePlus} size="xsm" />}
                      label="Add Screenshot"
                      onClick={() => shotInputRef.current?.click()}
                    />
                  </HStack>

                  {kit.screenshot_assets && kit.screenshot_assets.length > 0 && (
                    <HStack gap={1.5} wrap="wrap">
                      {kit.screenshot_assets.map((name) => (
                        <Card key={name} padding={2} elevation="none">
                          <Text type="code">{name}</Text>
                        </Card>
                      ))}
                    </HStack>
                  )}
                </VStack>
              </Section>
            </VStack>
          )}
        </VStack>
      </Card>

      {/* Target Site & Repository Profile */}
      <Card padding={5} elevation="low">
        <VStack gap={3}>
          <VStack gap={0.5}>
            <Heading level={3}>Target Site &amp; Repository Profile</Heading>
            <Text type="supporting" color="secondary">
              Configured via environment variables (.env) — paths scanned by SEO/GEO Auto-PRs and Schema Audits
            </Text>
          </VStack>
          <Divider />
          {siteProfile ? (
            <Grid columns={{ minWidth: 220, max: 3 }} gap={3}>
              <Section variant="muted" padding={3}>
                <VStack gap={0.5}>
                  <Text type="supporting" color="secondary">
                    Target Site
                  </Text>
                  <Text type="label">{siteProfile.site_name}</Text>
                  <Text type="code">{siteProfile.site_base_url}</Text>
                </VStack>
              </Section>
              <Section variant="muted" padding={3}>
                <VStack gap={0.5}>
                  <Text type="supporting" color="secondary">
                    Site Repo Path (OAS_REPO_PATH)
                  </Text>
                  <Text type="code">{siteProfile.repo_path || "Not configured"}</Text>
                  {siteProfile.github_repo && (
                    <Text type="supporting" color="secondary">
                      GitHub: {siteProfile.github_repo}
                    </Text>
                  )}
                </VStack>
              </Section>
              <Section variant="muted" padding={3}>
                <VStack gap={0.5}>
                  <Text type="supporting" color="secondary">
                    Public &amp; Migrations Dirs
                  </Text>
                  <Text type="code">Public: {siteProfile.site_public_dir}</Text>
                  <Text type="code">Migrations: {siteProfile.site_migrations_dir}</Text>
                </VStack>
              </Section>
            </Grid>
          ) : (
            <LoadingState text="Loading site profile..." />
          )}
        </VStack>
      </Card>
    </VStack>
  );
}
