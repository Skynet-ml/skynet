/**
 * The Settings modal's tabs: order, rail grouping, label, icon and search keywords.
 *
 * The modal renders its rail from this table and the Cmd+K search indexes it,
 * so a tab added here is searchable with no change to the search palette. The
 * `Record` over every tab makes a missing keyword key a type error.
 */

import {
  Bell,
  BookOpenText,
  BracketsCurly,
  ChartBar,
  ChatText,
  Code,
  CreditCard,
  HardDrive,
  HardDrives,
  Key,
  Lock,
  Palette,
  Plug,
  Shapes,
  ShieldCheck,
  Terminal,
  User,
  Package,
} from "@/shared/ui/icons";
import type { Icon } from "@/shared/ui/icons";
import { splitKeywords } from "@/shared/lib/app-pages";
import { msg } from "@/shared/lib/messages";
import { withoutHostedOnlyTabs } from "@/shared/lib/hosted-features";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { phoneControlBridge } from "@/shared/hooks/use-remote-control";

type MessageKey = Parameters<typeof msg>[0];

// Rail order, and so the group order: who you are, how runs work, what runs
// may reach, what they cost, then the admin tools.
const SETTINGS_TAB_ORDER = [
  "account",
  "security",
  "privacy",
  "notifications",
  "mods",
  "wizard",
  "chat",
  "code",
  "skills",
  "plugins",
  "clis",
  "providers",
  "connectors",
  "secrets",
  "api",
  "billing",
  "usage",
  "admin",
] as const;

export type SettingsTab = (typeof SETTINGS_TAB_ORDER)[number];

export type SettingsTabMeta = {
  icon: Icon;
  labelKey: MessageKey;
  /** Space/comma separated terms for what the tab contains, localized. */
  keywordsKey: MessageKey;
  /** Titles of the rows in the tab. The search lists each one. */
  rowKeys?: readonly MessageKey[];
  /** The same, for the rows that only the Mac app shows. */
  macRowKeys?: readonly MessageKey[];
  /** The same, for the rows that only the web shows. */
  webRowKeys?: readonly MessageKey[];
  /** The same, for the rows that the Mac app shows only while a hosted account is linked. */
  linkedRowKeys?: readonly MessageKey[];
  /** Titles that show only in some states, or that name data. The search finds the tab by them. */
  wordKeys?: readonly MessageKey[];
  /** The keywords (in place of `keywordsKey`), `rowKeys` and `wordKeys` of phone control, only in the desktop app of macOS and Windows. */
  phoneKeywordsKey?: MessageKey;
  phoneRowKeys?: readonly MessageKey[];
  phoneWordKeys?: readonly MessageKey[];
  group: "account" | "workflows" | "integrations" | "billing" | "system";
  adminOnly?: boolean;
};

export const SETTINGS_TABS: Record<SettingsTab, SettingsTabMeta> = {
  wizard: {
    icon: Shapes,
    labelKey: "settings.tab.wizard",
    keywordsKey: "app.shell.search.kw.wizard",
    rowKeys: [
      "settings.optimization.title",
      "settings.optimization.engine.label",
      "settings.optimization.task_model.label",
      "settings.optimization.reflection_model.label",
    ],
    webRowKeys: ["settings.setup_billing.label"],
    group: "workflows",
  },
  account: {
    icon: User,
    labelKey: "settings.tab.account",
    keywordsKey: "app.shell.search.kw.account",
    rowKeys: [
      "settings.account.role.label",
      "shared.language.switch_aria",
      "settings.account.theme.title",
      "settings.motion.label",
      "experience.level.title",
      "experience.rerun.label",
      "app.shell.account.docs",
      "legal.source_link",
    ],
    linkedRowKeys: ["settings.account.username.label"],
    wordKeys: ["settings.account.custom_theme.title"],
    group: "account",
  },
  notifications: {
    icon: Bell,
    labelKey: "settings.tab.notifications",
    keywordsKey: "app.shell.search.kw.notifications",
    rowKeys: [
      "settings.notifications.chat",
      "settings.notifications.sound",
      "settings.notifications.hold.label",
      "settings.notifications.hold.channels",
      "notifications.event.budget_near",
      "notifications.event.failed",
      "notifications.event.finished",
      "notifications.event.new_best",
      "notifications.event.stuck",
      "notifications.event.shared",
      "notifications.event.approval_needed",
      "notifications.event.question",
      "notifications.event.answer_ready",
      "notifications.event.product_news",
    ],
    wordKeys: ["notifications.channel.slack", "settings.notifications.grid.label"],
    group: "account",
  },
  chat: {
    icon: ChatText,
    labelKey: "settings.tab.chat",
    keywordsKey: "app.shell.search.kw.chat",
    rowKeys: [
      "settings.chat.send_key",
      "settings.chat.follow_up",
      "settings.chat.suggestions",
      "settings.chat.microphone",
      "settings.chat.size",
      "settings.chat.steps",
      "settings.chat.thinking",
      "settings.agent.code_mode.label",
      "settings.chat.file_links",
      "settings.chat.inline_code",
      "settings.chat.instructions",
    ],
    macRowKeys: [
      "settings.chat.links",
      "settings.chat.browser_home",
      "settings.agent.command_sandbox.label",
    ],
    group: "workflows",
  },
  code: {
    icon: BracketsCurly,
    labelKey: "settings.tab.code",
    keywordsKey: "app.shell.search.kw.code",
    rowKeys: [
      "settings.code.font",
      "settings.code.size",
      "settings.code.wrap",
      "settings.code.markers",
    ],
    macRowKeys: [
      "settings.terminal.title",
      "settings.terminal.cursor",
      "settings.terminal.blink",
      "settings.terminal.scrollback",
      "settings.terminal.copy",
    ],
    group: "workflows",
  },
  skills: {
    icon: BookOpenText,
    labelKey: "settings.tab.skills",
    keywordsKey: "app.shell.search.kw.skills",
    rowKeys: [],
    webRowKeys: ["settings.skills.title"],
    macRowKeys: [
      "settings.skills.sync.label",
      "settings.skills.sync.copies",
      "settings.skills.installed.title",
    ],
    group: "workflows",
  },
  plugins: {
    icon: Package,
    labelKey: "settings.tab.plugins",
    keywordsKey: "app.shell.search.kw.plugins",
    rowKeys: [],
    macRowKeys: [
      "settings.plugins.title",
      "settings.plugins.sync.label",
      "settings.plugins.directory",
    ],
    group: "workflows",
  },
  mods: {
    icon: Palette,
    labelKey: "settings.tab.mods",
    keywordsKey: "app.shell.search.kw.mods",
    rowKeys: ["settings.mods.title"],
    group: "account",
  },
  security: {
    icon: Lock,
    labelKey: "settings.tab.security",
    keywordsKey: "app.shell.search.kw.security",
    webRowKeys: [
      "settings.security.totp.label",
      "settings.security.passkeys.label",
      "settings.security.connected.label",
      "settings.security.macs.label",
    ],
    phoneKeywordsKey: "app.shell.search.kw.phone_control",
    phoneRowKeys: ["settings.phone.label", "settings.phone.awake.label", "settings.phone.log.label"],
    phoneWordKeys: [
      "settings.phone.pair.button",
      "settings.phone.phones.label",
      "settings.phone.all_chats.label",
      "settings.phone.folders.label",
      "settings.phone.mode.label",
      "settings.phone.full_access.label",
      "settings.phone.session_approval.label",
      "settings.phone.login.label",
    ],
    group: "account",
  },
  privacy: {
    icon: ShieldCheck,
    labelKey: "settings.tab.privacy",
    keywordsKey: "app.shell.search.kw.privacy",
    rowKeys: [
      "settings.privacy.analytics.label",
      "settings.model_privacy.label",
      "settings.privacy.clear_cache.label",
      "settings.privacy.export.label",
      "settings.privacy.delete.label",
      "legal.terms_link",
      "legal.privacy_link",
    ],
    linkedRowKeys: ["settings.privacy.copy_username.label", "settings.privacy.copy_email.label"],
    group: "account",
  },
  billing: {
    icon: CreditCard,
    labelKey: "settings.tab.billing",
    keywordsKey: "app.shell.search.kw.billing",
    rowKeys: [
      "billing.popover.title",
      "billing.action.add_funds",
      "billing.transactions.title",
      "billing.profile.title",
      "billing.payment_methods.title",
    ],
    group: "billing",
  },
  usage: {
    icon: ChartBar,
    labelKey: "settings.tab.usage",
    keywordsKey: "app.shell.search.kw.usage",
    wordKeys: [
      "localUsage.cost",
      "localUsage.tokens",
      "localUsage.totals",
      "localUsage.totals.cached",
      "localUsage.totals.uncached",
      "localUsage.totals.output",
      "localUsage.totals.savings",
      "localUsage.share.costByType",
      "localUsage.share.tokensByType",
      "localUsage.breakdown.models",
      "localUsage.extras",
      "localUsage.creditsLeft",
    ],
    group: "billing",
  },
  clis: {
    icon: Terminal,
    labelKey: "settings.tab.clis",
    keywordsKey: "app.shell.search.kw.clis",
    rowKeys: ["cli_settings.program.title", "cli_settings.env.title"],
    wordKeys: ["cli_accounts.title"],
    group: "integrations",
  },
  providers: {
    icon: Plug,
    labelKey: "settings.tab.providers",
    keywordsKey: "app.shell.search.kw.providers",
    rowKeys: ["settings.keys.json_title"],
    group: "integrations",
  },
  connectors: {
    icon: HardDrives,
    labelKey: "settings.tab.connectors",
    keywordsKey: "app.shell.search.kw.connectors",
    rowKeys: ["connectors.mcp.heading"],
    group: "integrations",
  },
  secrets: {
    icon: Key,
    labelKey: "settings.tab.secrets",
    keywordsKey: "app.shell.search.kw.secrets",
    rowKeys: ["settings.secrets.title"],
    group: "integrations",
  },
  api: {
    icon: Code,
    labelKey: "settings.tab.api",
    keywordsKey: "app.shell.search.kw.api",
    rowKeys: ["settings.api.title", "settings.api.docs_label", "settings.api.guide_label"],
    group: "integrations",
  },
  admin: {
    icon: HardDrive,
    labelKey: "settings.tab.admin",
    keywordsKey: "app.shell.search.kw.admin",
    rowKeys: ["settings.admin.storage.title", "settings.admin.activity.title"],
    group: "system",
    adminOnly: true,
  },
};

/**
 * List the tabs this user may open, in rail order. The Mac app leaves out the
 * web-only tabs, and the linked-only tabs while no hosted account is linked.
 * The web leaves out the Mac-only tabs.
 */
export function visibleSettingsTabs(isAdmin: boolean, hostedAvailable = true): SettingsTab[] {
  const usable = new Set(withoutHostedOnlyTabs(SETTINGS_TAB_ORDER, isLocalMode(), hostedAvailable));
  // The desktop app has no account security, but phone control is in that tab.
  if (phoneControlBridge()) usable.add("security");
  return SETTINGS_TAB_ORDER.filter(
    (tab) => usable.has(tab) && (isAdmin || !SETTINGS_TABS[tab].adminOnly),
  );
}

export type SettingsSearchEntry = {
  id: string;
  tab: SettingsTab;
  label: string;
  description: string;
  keywords: string[];
};

/** What the global search lists for Settings: each tab this user may open, then the rows in it. */
export function settingsSearchEntries(
  isAdmin: boolean,
  hostedAvailable: boolean,
): SettingsSearchEntry[] {
  const phone = phoneControlBridge() !== null;
  return visibleSettingsTabs(isAdmin, hostedAvailable).flatMap((tab) => {
    const meta = SETTINGS_TABS[tab];
    const label = msg(meta.labelKey);
    const rowKeys = [
      ...(meta.rowKeys ?? []),
      ...((isLocalMode() ? meta.macRowKeys : meta.webRowKeys) ?? []),
      ...((hostedAvailable ? meta.linkedRowKeys : undefined) ?? []),
      ...((phone ? meta.phoneRowKeys : undefined) ?? []),
    ];
    return [
      {
        id: tab,
        tab,
        label,
        description: msg("app.shell.search.settings_description"),
        keywords: [
          (phone && meta.phoneKeywordsKey) || meta.keywordsKey,
          ...(meta.wordKeys ?? []),
          ...((phone ? meta.phoneWordKeys : undefined) ?? []),
        ].flatMap((key) => splitKeywords(msg(key))),
      },
      ...rowKeys.map((key) => ({
        id: `${tab}-${key.replaceAll(".", "-")}`,
        tab,
        label: msg(key),
        description: label,
        keywords: [],
      })),
    ];
  });
}

/**
 * Pick the tab a `?settings=` link opens. A `request_secret` link made before
 * saved secrets had their own tab (SKY-973) still says `connectors`; it opens
 * the Secrets tab, where the name fills in.
 */
export function linkedSettingsTab(tab: string, params: URLSearchParams): string {
  return tab === "connectors" && params.has("secret") ? "secrets" : tab;
}
