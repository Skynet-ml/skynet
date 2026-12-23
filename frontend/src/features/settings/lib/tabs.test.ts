import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { createJiti } from "jiti";

const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});

const { linkedSettingsTab, searchSettingsTabs, SETTINGS_TABS, visibleSettingsTabs } = await jiti.import<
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

void test("the rail search finds a tab by its name or by a row in it", async () => {
  const { buildActiveCatalog } = await jiti.import<
    typeof import("../../../shared/lib/messages.server")
  >("../../../shared/lib/messages.server");
  const { msg } = await jiti.import<typeof import("../../../shared/lib/messages")>(
    "../../../shared/lib/messages",
  );
  const page = (localMode: boolean) =>
    Object.assign(globalThis, {
      window: { __APP_MESSAGES__: buildActiveCatalog("en"), __APP_ENV__: { localMode } },
    });
  try {
    page(false);
    const tabs = visibleSettingsTabs(false);
    assert.deepEqual(searchSettingsTabs(tabs, "  "), tabs);
    assert.deepEqual(searchSettingsTabs(tabs, "qqzzxx"), []);
    assert.ok(searchSettingsTabs(tabs, msg("settings.tab.privacy")).includes("privacy"));
    assert.ok(searchSettingsTabs(tabs, msg("settings.chat.send_key")).includes("chat"));
    const home = msg("settings.chat.browser_home");
    assert.equal(searchSettingsTabs(tabs, home).includes("chat"), false, "a Mac-only row");
    page(true);
    assert.ok(searchSettingsTabs(tabs, home).includes("chat"));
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
  "settings/components/LinkedMacsSection.tsx": ["security"],
  "settings/components/ModsTab.tsx": ["mods"],
  "settings/components/NotificationsTab.tsx": ["notifications"],
  "settings/components/OptimizationDefaults.tsx": ["wizard"],
  "settings/components/PrivacyTab.tsx": ["privacy"],
  "settings/components/SecurityTab.tsx": ["security"],
  "settings/components/SettingsModal.tsx": ["account", "privacy", "api", "admin"],
  "settings/components/SetupBillingSetting.tsx": ["wizard"],
  "settings/components/SlackConnectionSection.tsx": ["notifications"],
};

const EVENTS = ["budget_near", "failed", "finished", "new_best", "stuck", "shared", "product_news"];

/**
 * Titles that the source computes, in file order, with the keys that each can show. An empty
 * list is a name from data, or a helper whose callers pass a title that this test reads.
 */
const COMPUTED_TITLES: Record<string, string[][]> = {
  "billing/components/ByokKeysSection.tsx": [[]],
  "billing/components/WalletTab.tsx": [[], []],
  "connectors/components/LocalMcpServers.tsx": [[]],
  "connectors/components/McpConnectionsList.tsx": [[], [], []],
  "local-usage/components/LocalCliUsagePanel.tsx": [["localUsage.cost", "localUsage.tokens"]],
  "local-usage/components/TokenUsage.tsx": [
    ["localUsage.share.costByType", "localUsage.share.tokensByType"],
    ["cached", "uncached", "output", "savings"].map((name) => `localUsage.totals.${name}`),
  ],
  "settings/components/ConnectedAccounts.tsx": [[]],
  "settings/components/CustomThemeNote.tsx": [["settings.account.custom_theme.title"]],
  "settings/components/LinkedMacsSection.tsx": [[]],
  "settings/components/NotificationsTab.tsx": [EVENTS.map((name) => `notifications.event.${name}`)],
  "settings/components/OptimizationDefaults.tsx": [[]],
  "settings/components/PrivacyTab.tsx": [[]],
  "settings/components/SecurityTab.tsx": [[]],
  "settings/components/SettingsModal.tsx": [
    ["legal.terms_link", "legal.privacy_link", "legal.source_link"],
    [],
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
        : /\b(?:label|title)=\{(?:<span[^>]*>\{)?([^}]*)/.exec(rest);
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
          const { rowKeys = [], macRowKeys = [], webRowKeys = [] } = SETTINGS_TABS[tab];
          return [...rowKeys, ...macRowKeys, ...webRowKeys];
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

void test("each row title finds its tab, in English and Hebrew, only where the row shows", async () => {
  const { buildActiveCatalog } = await jiti.import<
    typeof import("../../../shared/lib/messages.server")
  >("../../../shared/lib/messages.server");
  const { msg } = await jiti.import<typeof import("../../../shared/lib/messages")>(
    "../../../shared/lib/messages",
  );
  try {
    for (const locale of ["en", "he"] as const)
      for (const localMode of [false, true]) {
        Object.assign(globalThis, {
          window: { __APP_MESSAGES__: buildActiveCatalog(locale), __APP_ENV__: { localMode } },
        });
        const tabs = visibleSettingsTabs(true);
        for (const tab of tabs) {
          const { rowKeys = [], macRowKeys = [], webRowKeys = [] } = SETTINGS_TABS[tab];
          for (const key of [...rowKeys, ...(localMode ? macRowKeys : webRowKeys)])
            assert.ok(searchSettingsTabs(tabs, msg(key)).includes(tab), `${locale} ${tab} ${key}`);
        }
        const billed = searchSettingsTabs(tabs, msg("settings.setup_billing.label"));
        assert.equal(billed.includes("wizard"), !localMode, "a web-only row");
      }
  } finally {
    Reflect.deleteProperty(globalThis, "window");
  }
});
