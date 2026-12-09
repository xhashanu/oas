import { useEffect, useState } from "react";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Link } from "@astryxdesign/core/Link";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Tab, TabList } from "@astryxdesign/core/TabList";
import { Text } from "@astryxdesign/core/Text";
import { EngineeringView } from "./EngineeringView";
import { GoalsOpsView } from "./GoalsOpsView";

export type GoalsCodeSubtab = "goals" | "bugs" | "prs";

export function GoalsCodeView({
  initialSubtab = "goals",
  onClearInitialSubtab,
  onNavigate,
  onNotify,
}: {
  initialSubtab?: GoalsCodeSubtab;
  onClearInitialSubtab?: () => void;
  onNavigate: (tab: string) => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [subtab, setSubtab] = useState<GoalsCodeSubtab>(initialSubtab);

  useEffect(() => {
    if (initialSubtab) {
      setSubtab(initialSubtab);
      onClearInitialSubtab?.();
    }
  }, [initialSubtab, onClearInitialSubtab]);

  return (
    <Layout
      height="auto"
      padding={0}
      header={
        <LayoutHeader hasDivider>
          <HStack justify="between" align="center" width="100%" gap={3} wrap="wrap">
            <VStack gap={0.5}>
              <Heading level={1}>Goals &amp; Code</Heading>
              <Text type="supporting" color="secondary">
                Daily/weekly sprint goals paired with unified bug reports, codebase SEO fixes, and external OSS PRs
              </Text>
            </VStack>
            <Link onClick={() => onNavigate("settings?tile=sync")}>
              Calendar &amp; Sheets Sync in Settings →
            </Link>
          </HStack>
        </LayoutHeader>
      }
      content={
        <LayoutContent padding={0}>
          <VStack gap={4}>
            <TabList
              value={subtab}
              onChange={(val) => setSubtab(val as GoalsCodeSubtab)}
              hasDivider
            >
              <Tab value="goals" label="Goals Board" />
              <Tab value="bugs" label="Bug Reports" />
              <Tab value="prs" label="Codebase & OSS PRs" />
            </TabList>

            {subtab === "goals" && (
              <GoalsOpsView embedded onNotify={onNotify} onNavigate={onNavigate} />
            )}

            {subtab === "bugs" && (
              <EngineeringView
                embedded
                section="bugs"
                onNotify={onNotify}
                onNavigate={onNavigate}
              />
            )}

            {subtab === "prs" && (
              <EngineeringView
                embedded
                section="prs"
                onNotify={onNotify}
                onNavigate={onNavigate}
              />
            )}
          </VStack>
        </LayoutContent>
      }
    />
  );
}
