import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { createJiti } from "jiti";

const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});

const { linkedSettingsTab, settingsSearchEntries, SETTINGS_TABS, visibleSettingsTabs } = await jiti.import<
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

type Tab = keyof typeof SETTINGS_TABS;

/** Each file under Settings that draws row titles, and the tabs it draws them in. */
const TITLE_FILES: Record<string, Tab[]> = {
  "billing/components/ByokJsonImport.tsx": ["providers"],
  "billing/components/ByokKeysSection.tsx": ["providers"],
  "billing/components/WalletTab.tsx": ["billing"],
  "connectors/components/LocalMcpServers.tsx": ["connectors"],
  "connectors/components/McpConnectionsList.tsx": ["connectors"],
  "connectors/components/SavedSecretsSection.tsx": ["secrets"],
  "experience/components/ExperienceLevelControl.tsx": ["account"],
  "local-usage/components/LocalCliUsagePanel.tsx": ["usage"],
  "local-usage/components/TokenUsage.tsx": ["usage"],
  "settings/components/ChatTab.tsx": ["chat"],
  "settings/components/CodeModeSetting.tsx": ["chat"],
  "settings/components/CodeTab.tsx": ["code"],
  "settings/components/CommandSandboxSetting.tsx": ["chat"],
  "settings/components/ColorThemeControl.tsx": ["account"],
  "settings/components/ConnectedAccounts.tsx": ["security"],
  "settings/components/CustomThemeNote.tsx": ["account"],
  "settings/components/InstalledPlugins.tsx": ["plugins"],
  "settings/components/InstalledSkills.tsx": ["skills"],
  "settings/components/LinkedMacsSection.tsx": ["security"],
  "settings/components/ModsTab.tsx": ["mods"],
  "settings/components/NotificationsTab.tsx": ["notifications"],
  "settings/components/OptimizationDefaults.tsx": ["wizard"],
  "settings/components/PhoneControlSection.tsx": ["security"],
  "settings/components/PrivacyTab.tsx": ["privacy"],
  "settings/components/SecurityTab.tsx": ["security"],
  "settings/components/SettingsModal.tsx": ["account", "privacy", "api", "admin"],
  "settings/components/SetupBillingSetting.tsx": ["wizard"],
  "settings/components/SkillsSync.tsx": ["skills"],
  "settings/components/SkillsTab.tsx": ["skills"],
  "settings/components/SlackConnectionSection.tsx": ["notifications"],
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
 * list is a name from data, or a helper whose callers pass a title that this test reads.
 */
const COMPUTED_TITLES: Record<string, string[][]> = {
  "billing/components/ByokKeysSection.tsx": [[]],
  "billing/components/WalletTab.tsx": [[], []],
  "connectors/components/LocalMcpServers.tsx": [[]],
  "connectors/components/McpConnectionsList.tsx": [[], [], []],
  "local-usage/components/LocalCliUsagePanel.tsx": [[]],
  "local-usage/components/TokenUsage.tsx": [
    ["localUsage.share.costByType", "localUsage.share.tokensByType"],
    ["cached", "uncached", "output", "savings"].map((name) => `localUsage.totals.${name}`),
  ],
  "settings/components/ConnectedAccounts.tsx": [[]],
  "settings/components/CustomThemeNote.tsx": [["settings.account.custom_theme.title"]],
  "settings/components/InstalledPlugins.tsx": [[]],
  "settings/components/InstalledSkills.tsx": [[]],
  "settings/components/LinkedMacsSection.tsx": [[]],
  "settings/components/NotificationsTab.tsx": [EVENTS.map((name) => `notifications.event.${name}`)],
  "settings/components/OptimizationDefaults.tsx": [[]],
  // The backend says which of these switches show, so the search does not list them.
  "settings/components/PhoneControlSection.tsx": [[]],
  "settings/components/PrivacyTab.tsx": [[]],
  "settings/components/SecurityTab.tsx": [[]],
  "settings/components/SettingsModal.tsx": [
    ["legal.terms_link", "legal.privacy_link", "legal.source_link"],
    [],
  ],
  "settings/components/SlackConnectionSection.tsx": [["notifications.channel.slack"]],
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
  for (const area of ["billing", "connectors", "experience", "local-usage", "settings"]) {
    const files = readdirSync(path.join(features, area), { recursive: true, encoding: "utf8" });
    for (const name of files.sort()) {
      const file = `${area}/${name}`;
      // PrefRows only passes its caller's label on.
      if (!name.endsWith(".tsx") || name.includes(".test.") || name.endsWith("PrefRows.tsx"))
        continue;
      // A dialog is not a part of a tab.
      if (name.endsWith("Dialog.tsx")) continue;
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
            ...(meta.phoneRowKeys ?? []),
            ...(meta.phoneWordKeys ?? []),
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

    // Phone control draws its rows only in the desktop app of macOS and Windows, and most of them only while it is on.
    const phone = SETTINGS_TABS.security;
    for (const localMode of [false, true])
      for (const bridge of [false, true]) {
        Object.assign(globalThis, {
          window: {
            __APP_MESSAGES__: buildActiveCatalog("en"),
            __APP_ENV__: { localMode },
            // Linux has the desktop app and no phone control.
            skynetDesktop: bridge ? { phoneControl: {} } : {},
          },
        });
        const entries = settingsSearchEntries(false, true).filter((entry) => entry.tab === "security");
        const drawn = localMode && bridge;
        // In the desktop app the tab holds only phone control, so it shows only with it.
        assert.equal(visibleSettingsTabs(false, true).includes("security"), !localMode || bridge);
        assert.equal(entries.some((entry) => entry.label === msg("settings.security.totp.label")), !localMode);
        const own = entries.find((entry) => entry.id === "security");
        // The words of account security find the tab only where it holds account security.
        for (const word of ["passkey", "2FA", "TOTP", "recovery"])
          assert.equal(!!own && fuzzyScoreEntry(word, own.label, own.keywords) > 0, !localMode, word);
        for (const word of ["phone", "remote"])
          assert.equal(!!own && fuzzyScoreEntry(word, own.label, own.keywords) > 0, drawn, word);
        for (const key of phone.phoneRowKeys!)
          assert.equal(entries.some((entry) => entry.label === msg(key)), drawn, key);
        for (const key of phone.phoneWordKeys!) {
          assert.ok(!entries.some((entry) => entry.label === msg(key)), key);
          assert.equal(!!own && fuzzyScoreEntry(msg(key), own.label, own.keywords) > 0, drawn, key);
        }
      }
  } finally {
    Reflect.deleteProperty(globalThis, "window");
  }
});
