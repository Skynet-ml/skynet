import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { createJiti } from "jiti";

import { PAIRED_ENV } from "../../../shared/lib/__fixtures__/paired-fetch.ts";

const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});

const { linkedSettingsTab, OWNER_ROWS, settingsSearchEntries, SETTINGS_TABS, visibleSettingsTabs } = await jiti.import<
  typeof import("./tabs")
>("./tabs");

void test("the Secrets tab comes right after Connectors, in the integrations group", () => {
  const tabs = visibleSettingsTabs(false);
  assert.equal(tabs[tabs.indexOf("connectors") + 1], "secrets");
  assert.equal(SETTINGS_TABS.secrets.group, "integrations");
  assert.equal(SETTINGS_TABS.secrets.labelKey, "settings.tab.secrets");
});

void test("an old connectors link that names a secret opens the Secrets tab", () => {
  assert.equal(linkedSettingsTab("connectors", new URLSearchParams("secret=MAPS_KEY")), "secrets");
  assert.equal(linkedSettingsTab("connectors", new URLSearchParams("connector_error=x")), "connectors");
  assert.equal(linkedSettingsTab("secrets", new URLSearchParams("secret=MAPS_KEY")), "secrets");
  assert.equal(linkedSettingsTab("billing", new URLSearchParams()), "billing");
});

void test("the search has a row for the Home screen widgets", () => {
  const { macRowKeys = [] } = SETTINGS_TABS.code;
  assert.ok(macRowKeys.includes("devices.title"));
  assert.ok(macRowKeys.includes("home_widgets.title"));
});

void test("the search of the Mac app finds the linked computers, in the Code tab", () => {
  Object.assign(globalThis, {
    window: { __APP_ENV__: { localMode: true, apiUrl: "http://127.0.0.1:1" }, location: { origin: "http://127.0.0.1" } },
  });
  try {
    for (const key of ["computer_links.title", "computer_links.ssh.title", "computer_links.ports.button"]) {
      const found = settingsSearchEntries(false, false).filter(({ id }) => id.endsWith(`-${key.replaceAll(".", "-")}`));
      assert.deepEqual(found.map(({ tab }) => tab), ["code"], key);
    }
  } finally {
    Reflect.deleteProperty(globalThis, "window");
  }
});

void test("a paired browser has the settings that its pairing opens, and no row of the owner", () => {
  Object.assign(globalThis, {
    window: { __APP_ENV__: PAIRED_ENV, location: { origin: "https://mac.test" } },
  });
  try {
    for (const linked of [false, true]) {
      const tabs = visibleSettingsTabs(false, linked);
      assert.deepEqual([...tabs].sort(), [
        "account",
        "chat",
        "clis",
        "code",
        "connectors",
        "notifications",
        "privacy",
        "secrets",
        "usage",
      ]);
      const found = settingsSearchEntries(false, linked);
      assert.deepEqual([...new Set(found.map(({ tab }) => tab))].sort(), [...tabs].sort());
      for (const key of OWNER_ROWS) assert.ok(!found.some(({ id }) => id.endsWith(`-${key.replaceAll(".", "-")}`)), key);
    }
  } finally {
    Reflect.deleteProperty(globalThis, "window");
  }
});

void test("a pairing without a scope has no tab that needs it", () => {
  const pairedScopes = "orchestration:read";
  Object.assign(globalThis, {
    window: { __APP_ENV__: { ...PAIRED_ENV, pairedScopes }, location: { origin: "https://mac.test" } },
  });
  try {
    assert.ok(!visibleSettingsTabs(false).includes("usage"));
    assert.ok(visibleSettingsTabs(false).includes("clis"));
  } finally {
    Reflect.deleteProperty(globalThis, "window");
  }
});

type Tab = keyof typeof SETTINGS_TABS;

/** Each file under Settings that draws row titles, and the tabs it draws them in. */
const TITLE_FILES: Record<string, Tab[]> = {
  "billing/components/ByokJsonImport.tsx": ["providers"],
  "billing/components/ByokKeysSection.tsx": ["providers"],
  "billing/components/WalletTab.tsx": ["billing"],
  "connectors/components/CodexApprovals.tsx": ["connectors"],
  "connectors/components/EngineMcpProjectSwitches.tsx": ["connectors"],
  "connectors/components/EngineMcpServers.tsx": ["connectors"],
  "connectors/components/LocalMcpServers.tsx": ["connectors"],
  "connectors/components/McpConnectionsList.tsx": ["connectors"],
  "connectors/components/SavedSecretsSection.tsx": ["secrets"],
  "connectors/components/SecretSourcesSection.tsx": ["secrets"],
  "connectors/components/SourceControlSection.tsx": ["connectors"],
  "experience/components/ExperienceLevelControl.tsx": ["account"],
  "local-usage/components/CliUpdateControls.tsx": ["usage"],
  "local-usage/components/LocalCliUsagePanel.tsx": ["usage"],
  "local-usage/components/OwnPrices.tsx": ["usage"],
  "local-usage/components/PublicPrices.tsx": ["usage"],
  "local-usage/components/TokenUsage.tsx": ["usage"],
  "local-usage/components/UsageAccess.tsx": ["usage"],
  "local-usage/components/UsageSources.tsx": ["usage"],
  "open-in-editor/components/EditorSetting.tsx": ["code"],
  "open-in-editor/components/EditorSettingRow.tsx": ["code"],
  "settings/components/AccessRow.tsx": ["api", "security"],
  "settings/components/AgentReportsRow.tsx": ["chat"],
  "settings/components/AnswerStreamingRow.tsx": ["chat"],
  "settings/components/ApiTab.tsx": ["api"],
  "settings/components/BrowserSettings.tsx": ["chat"],
  "settings/components/ChatDisplayRows.tsx": ["chat"],
  "settings/components/ChatRowLayoutRow.tsx": ["chat"],
  "settings/components/ChatTab.tsx": ["chat"],
  "settings/components/CodeModeSetting.tsx": ["chat"],
  "settings/components/CodeTab.tsx": ["code"],
  "settings/components/CommandSandboxSetting.tsx": ["chat"],
  "settings/components/ColorThemeControl.tsx": ["account"],
  "settings/components/ConnectedAccounts.tsx": ["security"],
  "settings/components/BackgroundActivityRows.tsx": ["code"],
  "settings/components/ConnectedMcpApps.tsx": ["api"],
  "settings/components/ContinueChatsRow.tsx": ["chat"],
  "settings/components/CustomThemeNote.tsx": ["account"],
  "settings/components/DatabaseRow.tsx": ["code"],
  "settings/components/DiffDefaultRows.tsx": ["code"],
  "settings/components/EngineCleanupRows.tsx": ["code"],
  "settings/components/EngineWorktreeRows.tsx": ["code"],
  "settings/components/FontRow.tsx": ["account", "code"],
  "settings/components/InstalledPlugins.tsx": ["plugins"],
  "settings/components/InstalledSkills.tsx": ["skills"],
  "settings/components/InterfaceFonts.tsx": ["account"],
  "settings/components/LegalRows.tsx": ["privacy"],
  "settings/components/LinkedMacsSection.tsx": ["security"],
  "settings/components/McpServers.tsx": ["api"],
  "settings/components/ModsTab.tsx": ["mods"],
  "settings/components/NotificationsTab.tsx": ["notifications"],
  "settings/components/OptimizationDefaults.tsx": ["wizard"],
  "settings/components/PrivacyTab.tsx": ["privacy"],
  "settings/components/SecurityTab.tsx": ["security"],
  "settings/components/StarRow.tsx": ["account"],
  "settings/components/SettingsModal.tsx": ["account", "privacy", "admin"],
  "settings/components/SetupBillingSetting.tsx": ["wizard"],
  "settings/components/SidebarLinkRows.tsx": ["chat"],
  "settings/components/SkillsSync.tsx": ["skills"],
  "settings/components/SkillsTab.tsx": ["skills"],
  "settings/components/SlackConnectionSection.tsx": ["notifications"],
  "settings/components/LocalEngineRow.tsx": ["code"],
  "settings/components/UpkeepSettings.tsx": ["code"],
  "settings/components/VoiceRows.tsx": ["chat"],
  "settings/components/WorktreeSettings.tsx": ["code"],
  "text-generation/components/WorktreeCleanupRows.tsx": ["code"],
};

const EVENTS = [
  "budget_near",
  "failed",
  "finished",
  "new_best",
  "stuck",
  "shared",
  "approval_needed",
  "question",
  "answer_ready",
  "product_news",
];

/**
 * Titles that the source computes, in file order, with the keys that each can show. An empty
 * list is a name from data, a part of a row that has its own title, or a helper whose callers
 * pass a title that this test reads.
 */
const COMPUTED_TITLES: Record<string, string[][]> = {
  "billing/components/ByokKeysSection.tsx": [[]],
  "billing/components/WalletTab.tsx": [[], []],
  "connectors/components/EngineMcpProjectSwitches.tsx": [[]],
  "connectors/components/EngineMcpServers.tsx": [[]],
  "connectors/components/LocalMcpServers.tsx": [[]],
  "connectors/components/McpConnectionsList.tsx": [[], [], []],
  "connectors/components/SourceControlSection.tsx": [[], [], [], []],
  "local-usage/components/LocalCliUsagePanel.tsx": [[]],
  "local-usage/components/TokenUsage.tsx": [
    ["localUsage.share.costByType", "localUsage.share.tokensByType"],
    ["cached", "uncached", "output", "savings"].map((name) => `localUsage.totals.${name}`),
  ],
  "local-usage/components/UsageAccess.tsx": [[]],
  "local-usage/components/UsageSources.tsx": [["localUsage.sources.title"]],
  "settings/components/AccessRow.tsx": [[]],
  "settings/components/BackgroundActivityRows.tsx": [
    ["git", "accounts", "power", "idle_power"].map((name) => `settings.activity.${name}`),
    ["pause_locked", "pause_low_power", "pause_battery"].map((name) => `settings.activity.${name}`),
  ],
  "settings/components/ChatRowLayoutRow.tsx": [[]],
  "settings/components/ConnectedAccounts.tsx": [[]],
  "settings/components/CustomThemeNote.tsx": [["settings.account.custom_theme.title"]],
  "settings/components/EngineWorktreeRows.tsx": [
    ["create", "remove"].map((name) => `settings.worktrees.layout.${name}`),
  ],
  "settings/components/FontRow.tsx": [["settings.fonts.interface", "settings.fonts.prompt", "settings.terminal.font"]],
  "settings/components/InstalledPlugins.tsx": [[]],
  "settings/components/InstalledSkills.tsx": [[]],
  "settings/components/NotificationsTab.tsx": [EVENTS.map((name) => `notifications.event.${name}`)],
  "settings/components/OptimizationDefaults.tsx": [[]],
  "settings/components/PrivacyTab.tsx": [[]],
  "settings/components/SecurityTab.tsx": [[]],
  "settings/components/LegalRows.tsx": [
    ["legal.terms_link", "legal.privacy_link", "legal.licences.link"],
  ],
  "settings/components/SettingsModal.tsx": [["legal.source_link"]],
  "settings/components/SlackConnectionSection.tsx": [["notifications.channel.slack"]],
  "settings/components/UpkeepSettings.tsx": [
    ["worktrees", "engine_database", "engine_files", "app_database", "app_files"].map(
      (name) => `settings.upkeep.size.${name}`,
    ),
  ],
  "settings/components/WorktreeSettings.tsx": [["settings.worktrees.folder", "settings.worktrees.setup"]],
  "text-generation/components/WorktreeCleanupRows.tsx": [
    ["inactive", "settled", "browser", "logs"].map((name) => `settings.cleanup.${name}`),
    ["on_delete", "on_merge", "unchanged"].map((name) => `settings.cleanup.${name}`),
  ],
};

/** The title of each settings row and section in a source file: its message key, or null when computed. */
function titlesOf(source: string): Array<string | null> {
  const titles: Array<string | null> = [];
  const marker =
    /<(?:SettingsRow|PrefSelect|PrefSwitch|CopyValueRow|HelpRow|Section|SettingsHeading)(?=[\s<>])|\bmodelRow\(|className=(?:\{(?:cn\([^)]*)?SETTINGS_TITLE_CLASS\)?\}|"[^"]*text-sm font-medium text-foreground[^"]*")/g;
  for (const { 0: found, index } of source.matchAll(marker)) {
    const rest = source.slice(index + found.length);
    const title = /^<(SettingsHeading)|^className/.test(found)
      ? /^[^>]*>\s*(?:<\w+[^>]*\/>\s*)?\{([^}]*)/.exec(rest)
      : found.startsWith("modelRow")
        ? /(msg\([^)]*)/.exec(rest)
        : /\b(?:label|title)=\{(?:<(?:span|TextBone)[^>]*>\{)?([^}]*)/.exec(rest);
    titles.push(/^\s*msg\("([^"]+)"/.exec(title?.[1] ?? "")?.[1] ?? null);
  }
  return titles;
}

void test("every row title in Settings is a search key of its tab", () => {
  const features = path.join(process.cwd(), "src/features");
  const problems: string[] = [];
  for (const area of ["billing", "connectors", "experience", "local-usage", "open-in-editor", "settings", "text-generation"]) {
    const files = readdirSync(path.join(features, area), { recursive: true, encoding: "utf8" });
    for (const name of files.sort()) {
      const file = `${area}/${name}`;
      // PrefRows only passes its caller's label on.
      if (!name.endsWith(".tsx") || name.includes(".test.") || name.endsWith("PrefRows.tsx"))
        continue;
      // A dialog is not a part of a tab.
      if (name.endsWith("Dialog.tsx")) continue;
      // Of this area, only the clean-up rows are listed as search keys.
      if (area === "text-generation" && !name.endsWith("WorktreeCleanupRows.tsx")) continue;
      const titles = titlesOf(readFileSync(path.join(features, file), "utf8"));
      if (!titles.length) continue;
      const tabs = TITLE_FILES[file];
      if (!tabs) {
        problems.push(`${file}: name its tab in TITLE_FILES`);
        continue;
      }
      const known = new Set<string>(
        tabs.flatMap((tab) => {
          const meta = SETTINGS_TABS[tab];
          return [
            ...(meta.rowKeys ?? []),
            ...(meta.macRowKeys ?? []),
            ...(meta.webRowKeys ?? []),
            ...(meta.linkedRowKeys ?? []),
            ...(meta.wordKeys ?? []),
          ];
        }),
      );
      const computed = COMPUTED_TITLES[file] ?? [];
      const count = titles.filter((title) => title === null).length;
      if (count !== computed.length)
        problems.push(`${file}: ${count} computed titles, ${computed.length} in COMPUTED_TITLES`);
      for (const key of [...titles.filter((title) => title !== null), ...computed.flat()])
        if (!known.has(key))
          problems.push(`${file}: ${key} is not a row key of ${tabs.join(", ")}`);
    }
  }
  assert.deepEqual(problems, []);
});

void test("the global search lists each tab and row, only where it shows", async () => {
  const { buildActiveCatalog } = await jiti.import<
    typeof import("../../../shared/lib/messages.server")
  >("../../../shared/lib/messages.server");
  const { msg } = await jiti.import<typeof import("../../../shared/lib/messages")>(
    "../../../shared/lib/messages",
  );
  const { fuzzyScoreEntry } = await jiti.import<typeof import("../../../shared/lib/fuzzy-score")>(
    "../../../shared/lib/fuzzy-score",
  );
  try {
    for (const locale of ["en", "he"] as const)
      for (const localMode of [false, true])
        for (const linked of localMode ? [false, true] : [true]) {
          Object.assign(globalThis, {
            window: { __APP_MESSAGES__: buildActiveCatalog(locale), __APP_ENV__: { localMode } },
          });
          const where = `${locale} local=${localMode} linked=${linked}`;
          const entries = settingsSearchEntries(true, linked);
          assert.equal(new Set(entries.map((entry) => entry.id)).size, entries.length, where);
          const tabs = visibleSettingsTabs(true, linked);
          assert.deepEqual([...new Set(entries.map((entry) => entry.tab))], tabs, where);
          const row = (tab: Tab, key: Parameters<typeof msg>[0]) =>
            entries.some(
              (entry) =>
                entry.tab === tab &&
                entry.label === msg(key) &&
                entry.description === msg(SETTINGS_TABS[tab].labelKey),
            );
          for (const tab of tabs) {
            const meta = SETTINGS_TABS[tab];
            for (const key of meta.rowKeys ?? []) assert.ok(row(tab, key), `${where} ${key}`);
            // A title that shows only in some states finds its tab.
            const own = entries.find((entry) => entry.id === tab)!;
            for (const key of meta.wordKeys ?? [])
              assert.ok(fuzzyScoreEntry(msg(key), own.label, own.keywords) > 0, `${where} ${key}`);
          }
          assert.equal(row("chat", "settings.chat.browser_home"), localMode, where);
          assert.equal(row("wizard", "settings.setup_billing.label"), !localMode, where);
          assert.equal(row("privacy", "settings.privacy.copy_email.label"), linked, where);
          assert.equal(tabs.includes("billing"), linked, where);
        }
    assert.ok(!settingsSearchEntries(false, true).some((entry) => entry.tab === "admin"));
  } finally {
    Reflect.deleteProperty(globalThis, "window");
  }
});
