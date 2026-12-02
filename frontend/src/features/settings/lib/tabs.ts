/**
 * The Settings modal's tabs: order, rail grouping, label, icon and search keywords.
 *
 * The modal renders its rail from this table and the Cmd+K search indexes it,
 * so a tab added here is searchable with no change to the search palette. The
 * `Record` over every tab makes a missing keyword key a type error.
 */

import {
  Bell,
  BracketsCurly,
  ChartBar,
  Code,
  CreditCard,
  HardDrive,
  HardDrives,
  Key,
  Lock,
  Plug,
  Shapes,
  ShieldCheck,
  User,
} from "@/shared/ui/icons";
import type { Icon } from "@/shared/ui/icons";
import type { msg } from "@/shared/lib/messages";
import { withoutHostedOnlyTabs } from "@/shared/lib/hosted-features";
import { isLocalMode } from "@/shared/lib/runtime-env";

type MessageKey = Parameters<typeof msg>[0];

const SETTINGS_TAB_ORDER = [
  "wizard",
  "account",
  "notifications",
  "code",
  "security",
  "privacy",
  "billing",
  "usage",
  "providers",
  "connectors",
  "secrets",
  "api",
  "admin",
] as const;

export type SettingsTab = (typeof SETTINGS_TAB_ORDER)[number];

export type SettingsTabMeta = {
  icon: Icon;
  labelKey: MessageKey;
  /** Space/comma separated terms for what the tab contains, localized. */
  keywordsKey: MessageKey;
  group: "workflows" | "preferences" | "access";
  adminOnly?: boolean;
};

export const SETTINGS_TABS: Record<SettingsTab, SettingsTabMeta> = {
  wizard: {
    icon: Shapes,
    labelKey: "settings.tab.wizard",
    keywordsKey: "app.shell.search.kw.wizard",
    group: "workflows",
  },
  account: {
    icon: User,
    labelKey: "settings.tab.account",
    keywordsKey: "app.shell.search.kw.account",
    group: "preferences",
  },
  notifications: {
    icon: Bell,
    labelKey: "settings.tab.notifications",
    keywordsKey: "app.shell.search.kw.notifications",
    group: "preferences",
  },
  code: {
    icon: BracketsCurly,
    labelKey: "settings.tab.code",
    keywordsKey: "app.shell.search.kw.code",
    group: "preferences",
  },
  security: {
    icon: Lock,
    labelKey: "settings.tab.security",
    keywordsKey: "app.shell.search.kw.security",
    group: "access",
  },
  privacy: {
    icon: ShieldCheck,
    labelKey: "settings.tab.privacy",
    keywordsKey: "app.shell.search.kw.privacy",
    group: "access",
  },
  billing: {
    icon: CreditCard,
    labelKey: "settings.tab.billing",
    keywordsKey: "app.shell.search.kw.billing",
    group: "access",
  },
  usage: {
    icon: ChartBar,
    labelKey: "settings.tab.usage",
    keywordsKey: "app.shell.search.kw.usage",
    group: "access",
  },
  providers: {
    icon: Plug,
    labelKey: "settings.tab.providers",
    keywordsKey: "app.shell.search.kw.providers",
    group: "access",
  },
  connectors: {
    icon: HardDrives,
    labelKey: "settings.tab.connectors",
    keywordsKey: "app.shell.search.kw.connectors",
    group: "access",
  },
  secrets: {
    icon: Key,
    labelKey: "settings.tab.secrets",
    keywordsKey: "app.shell.search.kw.secrets",
    group: "access",
  },
  api: {
    icon: Code,
    labelKey: "settings.tab.api",
    keywordsKey: "app.shell.search.kw.api",
    group: "access",
  },
  admin: {
    icon: HardDrive,
    labelKey: "settings.tab.admin",
    keywordsKey: "app.shell.search.kw.admin",
    group: "access",
    adminOnly: true,
  },
};

/**
 * List the tabs this user may open, in rail order. The Mac app leaves out the
 * web-only tabs, and the linked-only tabs while no hosted account is linked.
 * The web leaves out the Mac-only tabs.
 */
export function visibleSettingsTabs(isAdmin: boolean, hostedAvailable = true): SettingsTab[] {
  return withoutHostedOnlyTabs(
    SETTINGS_TAB_ORDER.filter((tab) => isAdmin || !SETTINGS_TABS[tab].adminOnly),
    isLocalMode(),
    hostedAvailable,
  );
}

/**
 * Pick the tab a `?settings=` link opens. A `request_secret` link made before
 * saved secrets had their own tab (SKY-973) still says `connectors`; it opens
 * the Secrets tab, where the name fills in.
 */
export function linkedSettingsTab(tab: string, params: URLSearchParams): string {
  return tab === "connectors" && params.has("secret") ? "secrets" : tab;
}
