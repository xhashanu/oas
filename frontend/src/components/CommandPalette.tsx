import React, { useEffect, useMemo } from "react";
import {
  AlertTriangle,
  Bot,
  Compass,
  Database,
  FileSearch,
  Globe,
  Hand,
  Inbox,
  KeyRound,
  LayoutDashboard,
  LineChart,
  Monitor,
  Moon,
  Palette,
  RefreshCw,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Sun,
  Target,
} from "lucide-react";
import { CommandPalette as AstryxCommandPalette } from "@astryxdesign/core/CommandPalette";
import { Icon } from "@astryxdesign/core/Icon";
import { HStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { createStaticSource, type SearchableItem } from "@astryxdesign/core/Typeahead";
import { useTheme } from "./ThemeProvider";

export type PaletteQuickAction =
  | "verify_pending"
  | "seo_batch"
  | "eval_goals"
  | "discover_directories"
  | "open_needs_human"
  | "edit_brand_kit"
  | "verify_submitted_backlinks";

export interface CommandPaletteProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onNavigate: (tab: string) => void;
  onQuickAction: (action: PaletteQuickAction) => void;
}

interface PaletteAux {
  group: string;
  keywords: string[];
  icon: React.ComponentType<React.SVGProps<SVGSVGElement>>;
}

type PaletteItem = SearchableItem<PaletteAux>;

const NAV_COMMANDS = [
  { id: "dashboard", label: "Dashboard — Daily Summary", group: "Workspace", icon: LayoutDashboard },
  { id: "human-tasks", label: "Human Tasks — Guided Step-by-Step Help", group: "Workspace", icon: Hand },
  { id: "domains", label: "Websites — All Tracked Sites & Logins", group: "Workspace", icon: Globe },
  { id: "inbox", label: "Inbox — Email & Replies", group: "Workspace", icon: Inbox },
  { id: "office", label: "AI Team — Virtual Office & Activity", group: "Workspace", icon: Bot },
  { id: "backlinks", label: "Link Building — Channels & Submissions", group: "Growth", icon: Compass },
  { id: "backlinks?subtab=live_browser", label: "Link Building — Guided Live Browser", group: "Growth", icon: Monitor },
  { id: "backlinks?subtab=drafts", label: "Link Building — Outreach Emails", group: "Growth", icon: FileSearch },
  { id: "backlinks?subtab=discovery", label: "Link Building — Find New Sites", group: "Growth", icon: Search },
  { id: "vault", label: "Saved Logins — Accounts & Profiles", group: "Growth", icon: KeyRound },
  { id: "seo", label: "SEO & Analytics — Traffic & Search Lift", group: "Growth", icon: LineChart },
  { id: "seo?subtab=audit", label: "SEO & Analytics — Page & AI Search Audit", group: "Growth", icon: Sparkles },
  { id: "seo?subtab=parity", label: "SEO & Analytics — Sitemap Check", group: "Growth", icon: Database },
  { id: "seo?subtab=catalog", label: "SEO & Analytics — Your Pages Catalog", group: "Growth", icon: Database },
  { id: "goals", label: "Goals & Site Fixes — Targets & Code Fixes", group: "Growth", icon: Target },
  { id: "settings", label: "Settings — All 9 Control Tiles", group: "Control", icon: Settings },
  { id: "settings?tile=autonomy", label: "Settings — Safety & Automation Rules", group: "Settings Tiles", icon: ShieldCheck },
  { id: "settings?tile=workspaces", label: "Settings — Connected Email Accounts", group: "Settings Tiles", icon: Globe },
  { id: "settings?tile=deliverability", label: "Settings — Email Health & Blocked List", group: "Settings Tiles", icon: ShieldCheck },
  { id: "settings?tile=browser", label: "Settings — Browser & Channel Preferences", group: "Settings Tiles", icon: Monitor },
  { id: "settings?tile=discovery", label: "Settings — Site Finder & Search Topics", group: "Settings Tiles", icon: Search },
  { id: "settings?tile=brand-kit", label: "Settings — Company Profile & Links", group: "Settings Tiles", icon: Palette },
  { id: "settings?tile=sync", label: "Settings — Analytics, Calendar & Sheets", group: "Settings Tiles", icon: RefreshCw },
  { id: "settings?tile=system", label: "Settings — System Status & Activity Log", group: "Settings Tiles", icon: Bot },
];

export function CommandPalette({
  open,
  onOpenChange,
  onNavigate,
  onQuickAction,
}: CommandPaletteProps) {
  const { resolvedTheme, toggleTheme } = useTheme();

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        onOpenChange(!open);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onOpenChange]);

  const items = useMemo<PaletteItem[]>(() => {
    const quickItems: PaletteItem[] = [
      {
        id: "action:open_needs_human",
        label: "Open Guided Human Tasks (Step-by-Step Help)",
        auxiliaryData: {
          group: "Quick Actions",
          keywords: ["captcha", "handoff", "human", "help", "login", "task"],
          icon: AlertTriangle,
        },
      },
      {
        id: "action:verify_pending",
        label: "Verify Pending Email Contacts",
        auxiliaryData: {
          group: "Quick Actions",
          keywords: ["email", "deliverability", "verify", "domains", "websites"],
          icon: ShieldCheck,
        },
      },
      {
        id: "action:seo_batch",
        label: "Run Website SEO & AI Search Audit",
        auxiliaryData: {
          group: "Quick Actions",
          keywords: ["seo", "geo", "audit", "batch", "pr"],
          icon: Sparkles,
        },
      },
      {
        id: "action:eval_goals",
        label: "Update Goal Progress",
        auxiliaryData: {
          group: "Quick Actions",
          keywords: ["goals", "kpi", "ops", "evaluate"],
          icon: Target,
        },
      },
      {
        id: "action:discover_directories",
        label: "Find New Directories to Submit Your Site",
        auxiliaryData: {
          group: "Quick Actions",
          keywords: ["backlink", "directory", "discover", "funnel"],
          icon: Compass,
        },
      },
      {
        id: "action:edit_brand_kit",
        label: "Edit Company Profile, Pitch & Links",
        auxiliaryData: {
          group: "Quick Actions",
          keywords: ["brand", "kit", "logo", "directory", "settings"],
          icon: Palette,
        },
      },
      {
        id: "action:verify_submitted_backlinks",
        label: "Check Whether Submitted Links Are Live",
        auxiliaryData: {
          group: "Quick Actions",
          keywords: ["verify", "live", "backlink", "links"],
          icon: ShieldCheck,
        },
      },
      {
        id: "action:toggle_theme",
        label: `Switch to ${resolvedTheme === "dark" ? "Light" : "Dark"} Theme`,
        auxiliaryData: {
          group: "Quick Actions",
          keywords: ["theme", "dark", "light", "mode", "color"],
          icon: resolvedTheme === "dark" ? Sun : Moon,
        },
      },
    ];

    const navItems: PaletteItem[] = NAV_COMMANDS.map((cmd) => ({
      id: `nav:${cmd.id}`,
      label: cmd.label,
      auxiliaryData: {
        group: cmd.group,
        keywords: [cmd.id, cmd.group, cmd.label],
        icon: cmd.icon,
      },
    }));

    return [...quickItems, ...navItems];
  }, [resolvedTheme]);

  const searchSource = useMemo(
    () =>
      createStaticSource(items, {
        keywords: (item) => item.auxiliaryData?.keywords ?? [],
      }),
    [items]
  );

  const handleSelect = (id: string) => {
    onOpenChange(false);
    if (id === "action:verify_pending") {
      onQuickAction("verify_pending");
    } else if (id === "action:seo_batch") {
      onQuickAction("seo_batch");
    } else if (id === "action:eval_goals") {
      onQuickAction("eval_goals");
    } else if (id === "action:discover_directories") {
      onQuickAction("discover_directories");
    } else if (id === "action:open_needs_human") {
      onQuickAction("open_needs_human");
    } else if (id === "action:edit_brand_kit") {
      onQuickAction("edit_brand_kit");
    } else if (id === "action:verify_submitted_backlinks") {
      onQuickAction("verify_submitted_backlinks");
    } else if (id === "action:toggle_theme") {
      toggleTheme();
    } else if (id.startsWith("nav:")) {
      onNavigate(id.slice(4));
    }
  };

  return (
    <AstryxCommandPalette
      isOpen={open}
      onOpenChange={onOpenChange}
      searchSource={searchSource}
      onValueChange={handleSelect}
      label="OAS Command Palette"
      emptySearchText="No matching views, domains, or commands."
      renderItem={(item) => {
        const ItemIcon = item.auxiliaryData?.icon ?? LayoutDashboard;
        return (
          <HStack justify="between" align="center" gap={3} width="100%">
            <HStack gap={2} align="center">
              <Icon icon={ItemIcon} size="xsm" />
              <Text type="body">{item.label}</Text>
            </HStack>
            {item.auxiliaryData?.group && (
              <Text type="supporting" color="secondary">
                {item.auxiliaryData.group}
              </Text>
            )}
          </HStack>
        );
      }}
    />
  );
}
