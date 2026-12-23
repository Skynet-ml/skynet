import assert from "node:assert/strict";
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
