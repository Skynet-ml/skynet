import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { registerHooks } from "node:module";
import { join } from "node:path";

import { COLOR_THEMES } from "../../../shared/lib/color-theme.ts";

// intake.ts reads chat modes through the "@/" alias, which node cannot resolve alone.
const chatModeUrl = new URL("../../../shared/lib/chat-mode.ts", import.meta.url).href;
const generalistFlagUrl = new URL("../../../shared/lib/generalist-flag.ts", import.meta.url).href;
const messagesStub = `data:text/javascript,${encodeURIComponent("export const msg = (k) => k;")}`;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/lib/chat-mode") return { shortCircuit: true, url: chatModeUrl };
    if (specifier === "@/shared/lib/generalist-flag") {
      return { shortCircuit: true, url: generalistFlagUrl };
    }
    if (specifier === "@/shared/lib/messages") return { shortCircuit: true, url: messagesStub };
    return nextResolve(specifier, context);
  },
});

const { INTAKE_LLM_PHASES } = await import("./intake.ts");
// setup-tour.ts reads the agent flag through the "@/" alias, so it loads after the hooks.
const { SETUP_STOPS, THEME_OPTIONS, arrowStep, billingChoices, resumeStopIndex, setupStops } =
  await import("./setup-tour.ts");

const SRC = join(import.meta.dirname, "../../..");
const CATALOG_DIR = join(SRC, "../../i18n/locales/ui");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "generated" ? [] : sources(path);
    return /\.tsx$/.test(name) ? [readFileSync(path, "utf8")] : [];
  });
}

/*
 * The tour stays short: every stop past this is one the user would skip.
 * Ten covers the two looks the user sees change behind the card (level
 * and theme), the one stop a billing answer can add (the key)
 * and the two places the user connects things (data sources and the update
 * grid).
 */
const MAX_SETUP_STOPS = 10;

test("the setup stays short and every stop is unique", () => {
  for (const billing of ["platform", "byok"] as const) {
    assert.ok(setupStops(billing).length <= MAX_SETUP_STOPS, `${billing}: too many stops`);
    assert.ok(setupStops(billing, true).length <= MAX_SETUP_STOPS, `${billing}: too many Mac stops`);
  }
  assert.equal(new Set(SETUP_STOPS.map((s) => s.id)).size, SETUP_STOPS.length);
});

test("the theme comes first and every settings question is asked once", () => {
  assert.equal(SETUP_STOPS[0]!.question, "theme");
  const asked = SETUP_STOPS.flatMap((s) => (s.question ? [s.question] : []));
  assert.deepEqual([...asked].sort(), ["theme", ...INTAKE_LLM_PHASES].sort());
});

test("the last stop is the New row", () => {
  assert.equal(SETUP_STOPS[SETUP_STOPS.length - 1]!.anchor, "new-chat");
});

test("with the agent on, the tour shows the chats and ends on starting a chat", () => {
  for (const local of [false, true]) {
    const stops = setupStops("platform", local, true);
    assert.ok(
      stops.some((s) => s.id === "chats"),
      `local=${local}`,
    );
    const last = stops[stops.length - 1]!;
    assert.equal(last.anchor, "new-chat");
    assert.equal(last.title, "experience.setup.start.title");
    assert.equal(last.body, "experience.setup.start.body");
  }
});

test("with the agent off, the tour skips the chats and ends on a new optimization", () => {
  for (const local of [false, true]) {
    const stops = setupStops("platform", local, false);
    assert.ok(!stops.some((s) => s.id === "chats" || s.sidebar === "chats"), `local=${local}`);
    // The same New row is there without the agent; finishing opens the submit page.
    const last = stops[stops.length - 1]!;
    assert.equal(last.anchor, "new-chat");
    assert.equal(last.title, "experience.setup.start.no_agent_title");
    assert.equal(last.body, "experience.setup.start.no_agent_body");
  }
});

test("the New row's anchor does not depend on the agent flag", () => {
  const actions = readFileSync(
    join(SRC, "features/sidebar/components/SidebarHeadingActions.tsx"),
    "utf8",
  );
  const sidebar = readFileSync(join(SRC, "features/sidebar/components/Sidebar.tsx"), "utf8");
  assert.ok(actions.includes('data-setup="new-chat"'));
  // The nav renders it first, with no flag guard.
  assert.match(sidebar, /aria-label=\{msg\([^)]*\)\}\s*>\s*<NewChatNavItem\s/);
});

test("every stop's anchor is on a real part of the app", () => {
  const code = sources(SRC).join("\n");
  for (const stop of SETUP_STOPS) {
    // The sidebar tags its nav entries through a `setupAnchor` prop, and its
    // Chats tab through a conditional `data-setup`.
    const tagged =
      code.includes(`data-setup="${stop.anchor}"`) ||
      new RegExp(`(setupAnchor|data-setup)=\\{[^}]*"${stop.anchor}"`).test(code);
    assert.ok(tagged, `no data-setup="${stop.anchor}" in the app`);
  }
});

test("the privacy question frames its real control in Settings", () => {
  const tabs = readFileSync(join(SRC, "features/settings/lib/tabs.ts"), "utf8");
  const privacyTab = readFileSync(join(SRC, "features/settings/components/PrivacyTab.tsx"), "utf8");
  const stop = SETUP_STOPS.find((s) => s.question === "privacy")!;
  assert.equal(stop.settings, "privacy");
  assert.ok(tabs.includes(`"${stop.settings}",`), `no Settings tab "${stop.settings}"`);
  assert.ok(privacyTab.includes(`data-setup="${stop.anchor}"`));
});

// The stops where the user sets the real controls, and the file that tags each anchor.
const HANDS_ON: Record<string, string> = {
  providers: "features/billing/components/ByokKeysSection.tsx",
  connectors: "features/connectors/components/ConnectorsTab.tsx",
  notifications: "features/settings/components/NotificationsTab.tsx",
  subscriptions: "features/local-runtime/components/CliSettingsTab.tsx",
};

test("each hands-on stop opens its Settings tab on the real controls, with no question", () => {
  const tabs = readFileSync(join(SRC, "features/settings/lib/tabs.ts"), "utf8");
  for (const [id, file] of Object.entries(HANDS_ON)) {
    const stop = SETUP_STOPS.find((s) => s.id === id)!;
    assert.ok(stop, `no "${id}" stop`);
    assert.equal(stop.question, undefined, `${id}: the user edits the real controls`);
    assert.ok(tabs.includes(`"${stop.settings}",`), `${id}: no Settings tab "${stop.settings}"`);
    assert.ok(readFileSync(join(SRC, file), "utf8").includes(`data-setup="${stop.anchor}"`));
  }
  assert.ok(!SETUP_STOPS.some((s) => s.anchor === "email-updates"), "the old email stop is back");
});

test("the Settings tabs the setup opens are ones every user sees", () => {
  const tabs = readFileSync(join(SRC, "features/settings/lib/tabs.ts"), "utf8");
  for (const stop of SETUP_STOPS) {
    if (!stop.settings) continue;
    const entry = tabs.slice(tabs.indexOf(`  ${stop.settings}: {`)).split("},")[0]!;
    assert.ok(!entry.includes("adminOnly"), `${stop.id}: Settings tab is admin-only`);
  }
});

test("only stops about a Settings control open Settings", () => {
  for (const stop of SETUP_STOPS) {
    if (stop.settings) {
      assert.ok(stop.question || stop.id in HANDS_ON, `${stop.id}: opens Settings`);
    }
  }
});

test("the model key stop shows only after a bring-your-own-key answer", () => {
  assert.ok(setupStops("byok").some((s) => s.id === "providers"));
  assert.ok(!setupStops("platform").some((s) => s.id === "providers"));
  assert.ok(setupStops("byok").length <= MAX_SETUP_STOPS);
});

test("the web app asks credits or an own key; the Mac app asks no billing question", () => {
  assert.deepEqual(
    billingChoices().map((c) => c.value),
    ["platform", "byok"],
  );
  for (const billing of ["platform", "byok"] as const) {
    const ids = setupStops(billing, true).map((s) => s.id);
    assert.ok(!ids.includes("billing") && !ids.includes("providers"), `${billing}: ${ids}`);
  }
  assert.ok(setupStops("byok").some((s) => s.id === "providers"));
  for (const locale of ["he", "en"]) {
    const catalog = JSON.parse(readFileSync(join(CATALOG_DIR, `${locale}.json`), "utf8"));
    for (const choice of billingChoices()) {
      assert.ok(catalog[choice.label], `${locale}: missing ${choice.label}`);
      assert.ok(catalog[choice.description], `${locale}: missing ${choice.description}`);
    }
  }
});

test("the Mac app asks no privacy question: its runs make no managed model calls", () => {
  for (const billing of ["platform", "byok"] as const) {
    assert.ok(setupStops(billing).some((s) => s.id === "privacy"), `${billing}: web lacks privacy`);
    assert.ok(!setupStops(billing, true).some((s) => s.id === "privacy"), `${billing}: Mac asks privacy`);
  }
});

test("the Mac app's connectors stop says where sign-in services connect", () => {
  const web = setupStops("platform").find((s) => s.id === "connectors")!;
  const mac = setupStops("platform", true).find((s) => s.id === "connectors")!;
  assert.equal(web.body, "experience.setup.connectors.body");
  assert.equal(mac.body, "experience.setup.connectors.body_local");
  // The Mac line is the only change; the stop still frames the same tab.
  assert.deepEqual({ ...mac, body: web.body }, web);
});

test("only the Mac app shows the subscriptions stop", () => {
  for (const billing of ["platform", "byok"] as const) {
    assert.ok(!setupStops(billing).some((s) => s.id === "subscriptions"), `${billing}: web shows it`);
    assert.ok(!setupStops(billing, false).some((s) => s.localOnly), `${billing}: web shows a Mac stop`);
    assert.equal(setupStops(billing, true).filter((s) => s.id === "subscriptions").length, 1);
  }
});

test("only the Mac app sets up its agents, just before the subscriptions", () => {
  for (const billing of ["platform", "byok"] as const) {
    assert.ok(
      !setupStops(billing, false).some((s) => s.id === "agents"),
      `${billing}: web shows it`,
    );
    const ids = setupStops(billing, true).map((s) => s.id);
    assert.equal(
      ids.indexOf("agents") + 1,
      ids.indexOf("subscriptions"),
      `${billing}: out of order`,
    );
  }
  const stop = SETUP_STOPS.find((s) => s.id === "agents")!;
  // The card holds the shared provider setup, so the stop opens no Settings tab and asks nothing.
  assert.equal(stop.settings, undefined);
  assert.equal(stop.question, undefined);
  const host = readFileSync(join(SRC, "features/experience/components/IntakeHost.tsx"), "utf8");
  assert.ok(host.includes('stop.id === "agents") return <ProviderSetupList />'));
});

test("only the Mac app with chats offers the project import, just before the last stop", () => {
  for (const billing of ["platform", "byok"] as const) {
    assert.ok(!setupStops(billing, false, true).some((s) => s.id === "projects"), `${billing}: web`);
    assert.ok(!setupStops(billing, true, false).some((s) => s.id === "projects"), `${billing}: no chats`);
    const ids = setupStops(billing, true, true).map((s) => s.id);
    assert.equal(ids.indexOf("projects"), ids.length - 2, `${billing}: out of order`);
  }
  const host = readFileSync(join(SRC, "features/experience/components/IntakeHost.tsx"), "utf8");
  assert.ok(host.includes('stop.id === "projects") return <ProjectImportStop />'));
});

test("the billing question opens the Billing tab in Settings", () => {
  const tabs = readFileSync(join(SRC, "features/settings/lib/tabs.ts"), "utf8");
  const wallet = readFileSync(join(SRC, "features/billing/components/WalletTab.tsx"), "utf8");
  const stop = SETUP_STOPS.find((s) => s.question === "billing")!;
  assert.equal(stop.settings, "billing");
  assert.ok(tabs.includes(`"${stop.settings}",`), `no Settings tab "${stop.settings}"`);
  assert.ok(wallet.includes(`data-setup="${stop.anchor}"`));
});

test("the theme stop offers every Settings theme", () => {
  assert.equal(SETUP_STOPS[0]!.question, "theme");
  assert.deepEqual(
    THEME_OPTIONS.map((o) => o.value),
    [...COLOR_THEMES],
  );
  for (const locale of ["he", "en"]) {
    const catalog = JSON.parse(readFileSync(join(CATALOG_DIR, `${locale}.json`), "utf8"));
    for (const option of THEME_OPTIONS) {
      assert.ok(catalog[option.label], `${locale}: missing ${option.label}`);
      assert.ok(catalog[option.description], `${locale}: missing ${option.description}`);
    }
  }
});

test("a setup back from a sign-in picks up at the stop it left", () => {
  const stops = setupStops("platform");
  assert.equal(stops[resumeStopIndex(stops, "notifications")]!.id, "notifications");
  assert.equal(stops[resumeStopIndex(stops, "connectors")]!.id, "connectors");
  assert.equal(resumeStopIndex(stops, undefined), 0);
  // The key stop is gone once the billing answer changed away from an own key.
  assert.equal(resumeStopIndex(stops, "providers"), 0);
});

test("every stop's copy exists in the base and English catalogs", () => {
  for (const locale of ["he", "en"]) {
    const catalog = JSON.parse(readFileSync(join(CATALOG_DIR, `${locale}.json`), "utf8"));
    for (const stop of SETUP_STOPS) {
      assert.ok(catalog[stop.title], `${locale}: missing ${stop.title}`);
      if (stop.body) assert.ok(catalog[stop.body], `${locale}: missing ${stop.body}`);
      if (stop.localBody) assert.ok(catalog[stop.localBody], `${locale}: missing ${stop.localBody}`);
      for (const key of [stop.noAgentTitle, stop.noAgentBody]) {
        if (key) assert.ok(catalog[key], `${locale}: missing ${key}`);
      }
    }
  }
});

test("side arrows step the setup in the reading direction, unless a control owns them", () => {
  const press = (key: string, extra: Partial<KeyboardEvent> = {}, owned = false) => ({
    key,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    defaultPrevented: false,
    target: { closest: () => (owned ? {} : null) } as unknown as EventTarget,
    ...extra,
  });
  assert.equal(arrowStep(press("ArrowRight"), false), 1);
  assert.equal(arrowStep(press("ArrowLeft"), false), -1);
  assert.equal(arrowStep(press("ArrowLeft"), true), 1);
  assert.equal(arrowStep(press("ArrowRight"), true), -1);
  assert.equal(arrowStep(press("ArrowDown"), false), 0);
  assert.equal(arrowStep(press("ArrowRight", { metaKey: true }), false), 0);
  assert.equal(arrowStep(press("ArrowRight", {}, true), false), 0);
  assert.equal(arrowStep({ ...press("ArrowRight"), target: null }, false), 1);
});

test("an arrow key that a control already took does not move the setup", () => {
  const press = {
    key: "ArrowRight",
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    target: null,
  };
  // A terminal or editor calls preventDefault when it handles the key itself.
  assert.equal(arrowStep({ ...press, defaultPrevented: true }, false), 0);
  assert.equal(arrowStep({ ...press, defaultPrevented: true }, true), 0);
  assert.equal(arrowStep({ ...press, defaultPrevented: false }, false), 1);
});
