import React from "react";
import {
  Bot,
  Compass,
  Globe,
  Inbox,
  KeyRound,
  LayoutDashboard,
  LineChart,
  LogOut,
  Moon,
  Search,
  Settings,
  ShieldAlert,
  ShieldCheck,
  Sun,
  Target,
} from "lucide-react";
import { AppShell as AstryxAppShell } from "@astryxdesign/core/AppShell";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Icon } from "@astryxdesign/core/Icon";
import { Kbd } from "@astryxdesign/core/Kbd";
import { Layout } from "@astryxdesign/core/Layout";
import { SideNav, SideNavHeading, SideNavItem, SideNavSection } from "@astryxdesign/core/SideNav";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { TopNav } from "@astryxdesign/core/TopNav";
import { Tooltip } from "@astryxdesign/core/Tooltip";
import { useTheme } from "./ThemeProvider";
import { StatusIndicator } from "./ui";

export interface NavItem {
  id: string;
  label: string;
  badge?: number;
}

export interface NavDomain {
  title: string;
  items: { id: string; label: string; icon: React.ComponentType<React.SVGProps<SVGSVGElement>> }[];
}

export const SIDEBAR_DOMAINS: NavDomain[] = [
  {
    title: "Workspace",
    items: [
      { id: "dashboard", label: "Dashboard", icon: LayoutDashboard },
      { id: "office", label: "Office Room", icon: Bot },
      { id: "domains", label: "Domains", icon: Globe },
      { id: "inbox", label: "Inbox", icon: Inbox },
    ],
  },
  {
    title: "Growth",
    items: [
      { id: "backlinks", label: "Backlink Studio", icon: Compass },
      { id: "vault", label: "Profiles & Vault", icon: KeyRound },
      { id: "seo", label: "SEO & Analytics", icon: LineChart },
      { id: "goals", label: "Goals & Code", icon: Target },
    ],
  },
  {
    title: "Control",
    items: [{ id: "settings", label: "Settings", icon: Settings }],
  },
];

export function AppShell({
  activeTab,
  onSelectTab,
  badges,
  wsConnected,
  outboundPaused,
  activeWorkers = 0,
  onOpenCommandPalette,
  onLogout,
  banner,
  children,
}: {
  activeTab: string;
  onSelectTab: (id: string) => void;
  badges: Record<string, number | undefined>;
  wsConnected: boolean;
  outboundPaused: boolean;
  activeWorkers?: number;
  onOpenCommandPalette: () => void;
  onLogout: () => void;
  banner?: React.ReactNode;
  children: React.ReactNode;
}) {
  const { resolvedTheme, toggleTheme } = useTheme();

  const sideNav = (
    <SideNav
      aria-label="OAS navigation"
      collapsible
      header={
        <SideNavHeading
          heading="OAS v2.0"
          subheading="Domain Growth OS"
          icon={<Badge variant="info" label="O2" />}
        />
      }
      footer={
        <Button
          variant="ghost"
          size="sm"
          width="100%"
          icon={<Icon icon={LogOut} size="sm" />}
          label="Lock Console"
          onClick={onLogout}
        />
      }
    >
      {SIDEBAR_DOMAINS.map((domain) => (
        <SideNavSection key={domain.title} title={domain.title}>
          {domain.items.map((item) => {
            const badgeVal = badges[item.id];
            return (
              <SideNavItem
                key={item.id}
                label={item.label}
                icon={<Icon icon={item.icon} size="sm" />}
                isSelected={activeTab === item.id}
                endContent={
                  badgeVal !== undefined && badgeVal > 0 ? (
                    <Badge
                      variant={item.id === "backlinks" || item.id === "vault" ? "warning" : "info"}
                      label={String(badgeVal)}
                    />
                  ) : undefined
                }
                onClick={() => onSelectTab(item.id)}
              />
            );
          })}
        </SideNavSection>
      ))}
    </SideNav>
  );

  const topNav = (
    <TopNav
      label="Operations command bar"
      centerContent={
        <Button
          variant="secondary"
          size="sm"
          icon={<Icon icon={Search} size="xsm" />}
          label="Jump to view, domain, or command..."
          endContent={<Kbd keys="mod+k" />}
          onClick={onOpenCommandPalette}
        />
      }
      endContent={
        <HStack gap={2} align="center" wrap="wrap">
          <Tooltip content="Open System, Jobs & Audit tile in Settings">
            <Button
              variant="secondary"
              size="sm"
              icon={<Icon icon={Bot} size="sm" color={activeWorkers > 0 ? "success" : "secondary"} />}
              label={activeWorkers === 1 ? "1 Worker" : `${activeWorkers} Workers`}
              onClick={() => onSelectTab("settings?tile=system")}
            />
          </Tooltip>

          <Tooltip content="Configure Outbound & Autonomy controls in Settings">
            <Button
              variant={outboundPaused ? "destructive" : "secondary"}
              size="sm"
              icon={<Icon icon={outboundPaused ? ShieldAlert : ShieldCheck} size="sm" />}
              label={outboundPaused ? "Outbound Paused" : "Outbound Active"}
              onClick={() => onSelectTab("settings?tile=autonomy")}
            />
          </Tooltip>

          <StatusIndicator
            variant={wsConnected ? "success" : "warning"}
            text={wsConnected ? "Live WS" : "Reconnecting"}
            isPulsing={wsConnected}
          />

          <Button
            variant="ghost"
            size="sm"
            isIconOnly
            label="Toggle color theme"
            icon={<Icon icon={resolvedTheme === "dark" ? Sun : Moon} size="sm" />}
            onClick={toggleTheme}
          />
        </HStack>
      }
    />
  );

  return (
    <AstryxAppShell
      height="fill"
      variant="wash"
      contentPadding={5}
      banner={banner}
      topNav={topNav}
      sideNav={sideNav}
    >
      <Layout height="auto" padding={0} contentWidth={1400}>
        <VStack gap={5}>{children}</VStack>
      </Layout>
    </AstryxAppShell>
  );
}
