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
import { HOME_WIDGETS_ON } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { withoutHostedOnlyTabs } from "@/shared/lib/hosted-features";
import { pairedMay } from "@/shared/lib/paired-may";
import { isLocalMode, isPairedBrowser } from "@/shared/lib/runtime-env";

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
    macRowKeys: ["settings.fonts.interface", "settings.fonts.prompt", "settings.fonts.smoothing", "app_update.title", "settings.star.label"],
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
      "settings.formatted_draft.title",
      "settings.chat.suggestions",
      "settings.chat.compact_idle",
      "settings.chat.microphones",
      "settings.chat.mic_test",
      "settings.chat.dictation_language",
      "settings.chat.dictation_model",
      "settings.chat.raw_audio",
      "settings.chat.remove_hesitation",
      "voice_words.title",
      "settings.chat.size",
      "settings.chat.steps",
      "settings.chat.thinking",
      "settings.agent.code_mode.label",
      "settings.chat.file_links",
      "settings.chat.inline_code",
      "settings.chat.width",
      "settings.chat.time_format",
      "settings.chat.open_at_last",
      "settings.chat.math",
      "settings.chat.instructions",
    ],
    macRowKeys: [
      "settings.slash_skills.title",
      "settings.chat.compact_background",
      "settings.chat.remove_repeats",
      "settings.chat.skip_silence",
      "speech.source",
      "speech.clean_up",
      "settings.chat.dictation_key",
      "text_generation.label",
      "text_rules.titles",
      "text_rules.commit_model",
      "text_rules.style",
      "text_rules.templates",
      "text_rules.branches",
      "text_generators.title",
      "project_rules.title",
      "review_guides.setting",
      "settings.chat.streaming",
      "settings.chat.continue",
      "settings.chat.agent_reports",
      "settings.chat.preview_width",
      "settings.chat.effort_display",
      "settings.chat.limits_as",
      "settings.chat.same_panel_width",
      "settings.chat.keep_place",
      "settings.chat.panel_motion",
      "settings.open_panels.title",
      "settings.fold_updates.title",
      "read_aloud.setting",
      "read_aloud.source",
      "settings.chat.side_chats",
      "settings.chat.pull_links",
      "settings.chat.links",
      "settings.chat.browser_home",
      "settings.browser.access",
      "settings.browser.project",
      "settings.browser.project_access",
      "settings.browser.profiles",
      "settings.browser.default_profile",
      "agent.browser.page_size",
      "agent.browser.zoom",
      "settings.browser.appearance",
      "settings.browser.search",
      "settings.browser.search_url",
      "settings.browser.floating",
      "settings.browser.rate",
      "settings.browser.keys",
      "settings.browser.mouse",
      "snap_shot.setting",
      "snap_shot.shortcut",
      "snap_shot.sound",
      "snap_shot.flash",
      "snap_shot.fly",
      "snap_shot.text",
      "desktop_behaviour.quit",
      "desktop_behaviour.ask_delete",
      "desktop_behaviour.ask_archive",
      "desktop_behaviour.ask_unpin",
      "desktop_behaviour.ask_terminal",
      "desktop_behaviour.menu_bar",
      "desktop_behaviour.badge",
      "settings.agent.command_sandbox.label",
      "accessibility.announcements",
      "accessibility.contrast",
      "accessibility.window_title",
      "organise_chats_settings.auto_done",
      "organise_chats_settings.on_merge",
      "organise_chats_settings.keep_pr",
      "organise_chats_settings.shelf",
      "organise_chats_settings.at_limit",
      "organise_chats_settings.snooze",
      "organise_chats_settings.hide_tagged",
      "settings.sidebar.issues",
      "settings.sidebar.pull_requests",
      "settings.sidebar.group_order",
      "settings.sidebar.row",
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
      "open_in_editor.setting",
      "settings.terminal.title",
      "settings.terminal.font",
      "settings.terminal.cursor",
      "settings.terminal.blink",
      "settings.terminal.scrollback",
      "settings.terminal.copy",
      "settings.worktrees.title",
      "settings.worktrees.default",
      "agent.worktree.from_origin",
      "local_engine.worktree.fast_checkout",
      "settings.worktrees.folder",
      "settings.worktrees.project",
      "settings.worktrees.setup",
      "settings.worktrees.submodules",
      "settings.worktrees.layout.create",
      "settings.worktrees.layout.remove",
      "settings.upkeep.title",
      "settings.upkeep.restart",
      "keep_awake.label",
      "background_service.label",
      "settings.local_engine.label",
      "settings.upkeep.cleanup",
      "settings.upkeep.run",
      "settings.activity.level",
      "settings.activity.git",
      "settings.activity.accounts",
      "settings.activity.power",
      "settings.activity.idle_power",
      "settings.activity.behind",
      "settings.activity.pause_locked",
      "settings.activity.pause_low_power",
      "settings.activity.pause_battery",
      "settings.cleanup.on_delete",
      "settings.cleanup.on_merge",
      "settings.cleanup.inactive",
      "settings.cleanup.settled",
      "settings.cleanup.unchanged",
      "settings.cleanup.keep",
      "settings.cleanup.browser",
      "settings.code.diff_space",
      "settings.code.diff_files",
      "settings.code.diff_hues",
      "settings.cleanup.logs",
      "settings.cleanup.old_tool_calls",
      "settings.cleanup.run",
      "settings.database.shrink",
      "settings.upkeep.size.worktrees",
      "settings.upkeep.size.engine_database",
      "settings.upkeep.size.engine_files",
      "settings.upkeep.size.app_database",
      "settings.upkeep.size.app_files",
      "devices.title",
      "devices.agents",
      "devices.platform_ios",
      "devices.platform_android",
      "devices.on_this_computer",
      "devices.sources",
      "devices.versions",
      "phone_access.title",
      "phone_access.network",
      "phone_access.tailscale",
      "phone_access.devices",
      "computer_links.title",
      "computer_links.ssh.title",
      "computer_links.ports.button",
      "t3_connect.title",
      "t3_connect.tunnel",
      "t3_connect.publish",
      "guest_link.setting",
      "agent.hotkeys.title",
      ...(HOME_WIDGETS_ON ? (["home_widgets.title"] as const) : []),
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
      "settings.browser.project",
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
    macRowKeys: ["custom_frontends.label"],
    group: "account",
  },
  security: {
    icon: Lock,
    labelKey: "settings.tab.security",
    keywordsKey: "app.shell.search.kw.security",
    rowKeys: [
      "settings.security.totp.label",
      "settings.security.passkeys.label",
      "settings.security.connected.label",
      "settings.security.macs.label",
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
    macRowKeys: ["broadcast_mode.label", "telemetry.label", "legal.licences.link"],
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
      "localUsage.reset.weekly",
      "localUsage.sources.title",
      "localUsage.publicPrices.title",
      "localUsage.prices.title",
      "localUsage.updateAllTitle",
      "localUsage.autoUpdate",
      "wrapped.name",
    ],
    group: "billing",
  },
  clis: {
    icon: Terminal,
    labelKey: "settings.tab.clis",
    keywordsKey: "app.shell.search.kw.clis",
    rowKeys: ["cli_settings.program.title", "cli_settings.env.title"],
    wordKeys: ["cli_accounts.title", "diagnostics.title", "trace_server.title"],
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
    macRowKeys: ["source_control.title", "source_control.merge_method", "issues.trackers.title", "connectors.engine_mcp.title", "settings.browser.project", "connectors.codex_approvals.title"],
    group: "integrations",
  },
  secrets: {
    icon: Key,
    labelKey: "settings.tab.secrets",
    keywordsKey: "app.shell.search.kw.secrets",
    rowKeys: ["settings.secrets.title"],
    macRowKeys: ["secret_sources.title"],
    group: "integrations",
  },
  api: {
    icon: Code,
    labelKey: "settings.tab.api",
    keywordsKey: "app.shell.search.kw.api",
    rowKeys: [
      "settings.api.title",
      "settings.api.docs_label",
      "settings.api.guide_label",
      "settings.mcp.optimization.title",
    ],
    macRowKeys: [
      "settings.mcp.cli.title",
      "settings.mcp.tunnel.title",
      "settings.mcp.apps.title",
      "outside_apps.title",
    ],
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
 * The tabs of a paired browser: this browser's own choices, and what the
 * backend's table of a paired browser opens (`paired_access.py`). A new tab
 * stays out until somebody adds it here. The value is the call that the tab
 * cannot do without: a pairing with fewer scopes has no such tab.
 */
const PAIRED_TABS: Partial<Record<SettingsTab, string | null>> = {
  account: null,
  privacy: null,
  notifications: null,
  chat: null,
  code: null,
  clis: "POST /local/engine/v1/providers/list",
  connectors: "POST /local/engine/v1/mcp/servers",
  secrets: "POST /local/engine/v1/secretSources/list",
  usage: "GET /local/cli-usage",
};

/**
 * The rows and sections of those tabs that only the computer's owner has: they
 * need the owner's Skynet account, the desktop app, or a call that the table refuses.
 */
export const OWNER_ROWS: readonly MessageKey[] = [
  "settings.account.role.label",
  "settings.account.username.label",
  "settings.account.custom_theme.title",
  "experience.level.title",
  "experience.rerun.label",
  "app.shell.account.docs",
  "legal.source_link",
  "app_update.title",
  "settings.star.label",
  "computer_links.ssh.title",
  "settings.privacy.analytics.label",
  "settings.model_privacy.label",
  "settings.privacy.clear_cache.label",
  "settings.privacy.export.label",
  "settings.privacy.delete.label",
  "settings.privacy.copy_username.label",
  "settings.privacy.copy_email.label",
  "telemetry.label",
  "settings.notifications.hold.label",
  "settings.notifications.hold.channels",
  "notifications.event.budget_near",
  "notifications.event.failed",
  "notifications.event.finished",
  "notifications.event.new_best",
  "notifications.event.stuck",
  "notifications.event.shared",
  "notifications.event.approval_needed",
  "settings.chat.dictation_language",
  "settings.chat.dictation_model",
  "settings.agent.code_mode.label",
  "settings.agent.command_sandbox.label",
  "settings.chat.instructions",
  "settings.chat.links",
  "settings.chat.browser_home",
  "settings.browser.profiles",
  "settings.browser.default_profile",
  "agent.browser.page_size",
  "agent.browser.zoom",
  "settings.browser.appearance",
  "settings.browser.search",
  "settings.browser.search_url",
  "settings.browser.floating",
  "settings.browser.rate",
  "settings.browser.keys",
  "settings.browser.mouse",
  "snap_shot.setting",
  "snap_shot.shortcut",
  "snap_shot.sound",
  "snap_shot.flash",
  "snap_shot.fly",
  "snap_shot.text",
  "desktop_behaviour.quit",
  "desktop_behaviour.ask_delete",
  "desktop_behaviour.ask_archive",
  "desktop_behaviour.ask_unpin",
  "desktop_behaviour.ask_terminal",
  "desktop_behaviour.menu_bar",
  "desktop_behaviour.badge",
  "open_in_editor.setting",
  "settings.upkeep.restart",
  "keep_awake.label",
  "background_service.label",
  "settings.local_engine.label",
  "settings.upkeep.cleanup",
  "settings.upkeep.run",
  "settings.activity.level",
  "settings.activity.git",
  "settings.activity.accounts",
  "settings.activity.power",
  "settings.activity.idle_power",
  "settings.activity.behind",
  "settings.activity.pause_locked",
  "settings.activity.pause_low_power",
  "settings.activity.pause_battery",
  "settings.upkeep.size.worktrees",
  "settings.upkeep.size.engine_database",
  "settings.upkeep.size.engine_files",
  "settings.upkeep.size.app_database",
  "settings.upkeep.size.app_files",
  "phone_access.network",
  "phone_access.tailscale",
  "t3_connect.title",
  "t3_connect.tunnel",
  "t3_connect.publish",
  "cli_settings.program.title",
  "cli_settings.env.title",
  "connectors.mcp.heading",
  "settings.secrets.title",
  "localUsage.publicPrices.title",
  "localUsage.updateAllTitle",
  "localUsage.autoUpdate",
];

/** Whether Settings shows this row or section in this browser. */
function rowShown(key: MessageKey): boolean {
  return !isPairedBrowser() || !OWNER_ROWS.includes(key);
}

/**
 * List the tabs this user may open, in rail order. The Mac app leaves out the
 * web-only tabs, and the linked-only tabs while no hosted account is linked.
 * The web leaves out the Mac-only tabs. A paired browser has only `PAIRED_TABS`.
 */
export function visibleSettingsTabs(isAdmin: boolean, hostedAvailable = true): SettingsTab[] {
  if (isPairedBrowser())
    return SETTINGS_TAB_ORDER.filter((tab) => {
      const call = PAIRED_TABS[tab];
      return call === null || (call !== undefined && pairedMay(call));
    });
  return withoutHostedOnlyTabs(
    SETTINGS_TAB_ORDER.filter((tab) => isAdmin || !SETTINGS_TABS[tab].adminOnly),
    isLocalMode(),
    hostedAvailable,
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
  return visibleSettingsTabs(isAdmin, hostedAvailable).flatMap((tab) => {
    const meta = SETTINGS_TABS[tab];
    const label = msg(meta.labelKey);
    const rowKeys = [
      ...(meta.rowKeys ?? []),
      ...((isLocalMode() ? meta.macRowKeys : meta.webRowKeys) ?? []),
      ...((hostedAvailable ? meta.linkedRowKeys : undefined) ?? []),
    ].filter(rowShown);
    return [
      {
        id: tab,
        tab,
        label,
        description: msg("app.shell.search.settings_description"),
        keywords: [meta.keywordsKey, ...(meta.wordKeys ?? []).filter(rowShown)].flatMap((key) =>
          splitKeywords(msg(key)),
        ),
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
