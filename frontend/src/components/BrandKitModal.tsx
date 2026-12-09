import React, { useEffect, useRef, useState } from "react";
import { ImagePlus, Upload } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { Section } from "@astryxdesign/core/Section";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import { api, BrandKit } from "../api/client";
import { LoadingState } from "./ui";

export function BrandKitModal({
  isOpen,
  onOpenChange,
  onNotify,
  onSaved,
}: {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
  onSaved?: () => void;
}) {
  const [kit, setKit] = useState<BrandKit | null>(null);
  const [categoriesInput, setCategoriesInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState<"logo" | "screenshot" | null>(null);
  const [logoBlobUrl, setLogoBlobUrl] = useState<string | null>(null);
  const logoInputRef = useRef<HTMLInputElement | null>(null);
  const shotInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!isOpen) return;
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
  }, [isOpen, onNotify]);

  useEffect(() => {
    let revoked = false;
    let currentUrl: string | null = null;
    if (!isOpen || !kit?.logo_asset) {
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
  }, [isOpen, kit?.logo_asset]);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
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
      onOpenChange(false);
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
    <Dialog isOpen={isOpen} onOpenChange={onOpenChange} width={680} purpose="form" padding={0}>
      <form onSubmit={(e) => void handleSave(e)}>
        <Layout
          height="auto"
          header={
            <DialogHeader
              title="Backlink Brand Kit"
              subtitle="Stored in system_config and reused across directory, contact-form, and PR submissions"
              onOpenChange={onOpenChange}
              hasDivider
            />
          }
          content={
            <LayoutContent padding={4}>
              {loading || !kit ? (
                <LoadingState text="Loading brand kit..." />
              ) : (
                <VStack gap={4}>
                  <FormLayout>
                    <HStack gap={3} align="center" wrap="wrap">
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
                    </HStack>

                    <HStack gap={3} align="center" wrap="wrap">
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
                    </HStack>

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

                    <TextInput
                      label="Categories / Tags (comma-separated)"
                      value={categoriesInput}
                      onChange={(val) => setCategoriesInput(val)}
                    />

                    <HStack gap={3} align="center" wrap="wrap">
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
                    </HStack>

                    <TextArea
                      label="Founder / Profile Bio (for AboutMe, Crunchbase, ProductHunt)"
                      rows={2}
                      value={kit.founder_bio ?? ""}
                      onChange={(val) => setKit({ ...kit, founder_bio: val })}
                    />

                    <HStack gap={3} align="center" wrap="wrap">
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
                    </HStack>

                    <HStack gap={3} align="center" wrap="wrap">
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
                    </HStack>
                  </FormLayout>

                  <Divider />

                  <Section variant="muted" padding={3}>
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
                          type="button"
                          variant="secondary"
                          size="sm"
                          isLoading={uploading === "logo"}
                          icon={<Upload className="w-3.5 h-3.5" />}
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
                          type="button"
                          variant="secondary"
                          size="sm"
                          isLoading={uploading === "screenshot"}
                          icon={<ImagePlus className="w-3.5 h-3.5" />}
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
            </LayoutContent>
          }
          footer={
            <LayoutFooter hasDivider>
              <HStack justify="end" gap={2}>
                <Button
                  type="button"
                  variant="secondary"
                  label="Cancel"
                  onClick={() => onOpenChange(false)}
                />
                <Button
                  type="submit"
                  variant="primary"
                  isLoading={saving}
                  isDisabled={saving || !kit}
                  label={saving ? "Saving..." : "Save Brand Kit"}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </form>
    </Dialog>
  );
}
