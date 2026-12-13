import { useEffect, useState } from "react";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { CatalogView } from "./CatalogView";
import { GrowthSeoView } from "./GrowthSeoView";
import { KeywordResearchView } from "./KeywordResearchView";
import { SeoAuditStudioView } from "./SeoAuditStudioView";

export type SeoAnalyticsSubtab = "trends" | "keywords" | "audit" | "parity" | "catalog";

export function SeoAnalyticsView({
  initialSubtab = "trends",
  onClearInitialSubtab,
  initialAuditUrl,
  onClearInitialAuditUrl,
  onOpenSeoAudit,
  onNavigate,
  onNotify,
}: {
  initialSubtab?: SeoAnalyticsSubtab;
  onClearInitialSubtab?: () => void;
  initialAuditUrl?: string | null;
  onClearInitialAuditUrl?: () => void;
  onOpenSeoAudit: (url: string) => void;
  onNavigate: (tab: string) => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [subtab, setSubtab] = useState<SeoAnalyticsSubtab>(initialSubtab);

  useEffect(() => {
    if (initialSubtab) {
      setSubtab(initialSubtab);
      onClearInitialSubtab?.();
    }
  }, [initialSubtab, onClearInitialSubtab]);

  useEffect(() => {
    if (initialAuditUrl) {
      setSubtab("audit");
    }
  }, [initialAuditUrl]);

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        <LayoutHeader hasDivider>
          <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={1}>SEO &amp; Analytics</Heading>
              <Text type="supporting" color="secondary">
                Track search traffic, inspect pages for SEO improvements, check sitemaps, and browse your site catalog
              </Text>
            </VStack>
            <Link onClick={() => onNavigate("settings?tile=sync")}>
              Manage Analytics Connections
            </Link>
          </HStack>
        </LayoutHeader>
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={4}>
            <TabList
              value={subtab}
              onChange={(val) => setSubtab(val as SeoAnalyticsSubtab)}
              hasDivider
            >
              <Tab value="trends" label="Trends & PR Lift" />
              <Tab value="keywords" label="Keyword Research" />
              <Tab value="audit" label="SEO / GEO Audit Studio" />
              <Tab value="parity" label="Sitemap Parity" />
              <Tab value="catalog" label="Site Catalog" />
            </TabList>

            {subtab === "trends" && (
              <GrowthSeoView
                embedded
                onNotify={onNotify}
                onNavigate={onNavigate}
                onOpenSeoAudit={(url) => {
                  onOpenSeoAudit(url);
                  setSubtab("audit");
                }}
              />
            )}

            {subtab === "keywords" && (
              <KeywordResearchView onNavigate={onNavigate} onNotify={onNotify} />
            )}

            {subtab === "audit" && (
              <SeoAuditStudioView
                embedded
                mode="audit"
                onNotify={onNotify}
                initialAuditUrl={initialAuditUrl}
                onClearInitialUrl={onClearInitialAuditUrl}
              />
            )}

            {subtab === "parity" && (
              <SeoAuditStudioView
                embedded
                mode="parity"
                onNotify={onNotify}
              />
            )}

            {subtab === "catalog" && (
              <CatalogView
                embedded
                onNotify={onNotify}
                onNavigate={onNavigate}
                onOpenSeoAudit={(url) => {
                  onOpenSeoAudit(url);
                  setSubtab("audit");
                }}
              />
            )}
          </VStack>
        </LayoutContent>
      }
    />
  );
}
