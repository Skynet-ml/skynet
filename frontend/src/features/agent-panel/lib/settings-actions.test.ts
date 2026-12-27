import assert from "node:assert/strict";
import { test } from "node:test";

import {
  parseAgentNavigation,
  parseAppearancePatch,
  parseCustomThemePatch,
} from "./settings-actions.ts";

test("open_page results become a settings tab or an in-app route", () => {
  assert.deepEqual(parseAgentNavigation({ navigate: { kind: "settings", tab: "billing" } }), {
    kind: "settings",
    tab: "billing",
  });
  assert.deepEqual(parseAgentNavigation('{"navigate":{"kind":"route","path":"/datasets"}}'), {
    kind: "route",
    path: "/datasets",
  });
});

test("unsafe or malformed navigation is ignored", () => {
  for (const path of ["//evil.example", "https://evil.example", "/../x", "javascript:alert(1)"]) {
    assert.equal(parseAgentNavigation({ navigate: { kind: "route", path } }), null);
  }
  assert.equal(parseAgentNavigation({ navigate: { kind: "settings", tab: "" } }), null);
  assert.equal(parseAgentNavigation("not json"), null);
  assert.equal(parseAgentNavigation(null), null);
});

// SKY-631, SKY-651, SKY-1058: a route keeps its exact path and takes no query.
test("a route takes no query string and rejects open-redirect shapes", () => {
  for (const path of [
    "//evil.com",
    "/submit?folder=x",
    "/optimizations?a=1",
    "/datasets?next=https://x",
    "/datasets?next=//evil.com",
    "/datasets?a=b\\c",
    "/datasets?a=user@evil.com",
    "/datasets#frag",
    "/datasets?",
    "/datasets?a=%2F%2Fevil.com",
  ]) {
    assert.equal(parseAgentNavigation({ navigate: { kind: "route", path } }), null, path);
  }
});

test("a route path is at most 200 characters in total, as on the backend", () => {
  const at200 = `/datasets/${"a".repeat(200 - "/datasets/".length)}`;
  assert.equal(at200.length, 200);
  assert.deepEqual(parseAgentNavigation({ navigate: { kind: "route", path: at200 } }), {
    kind: "route",
    path: at200,
  });
  assert.equal(parseAgentNavigation({ navigate: { kind: "route", path: `${at200}a` } }), null);
});

test("appearance patches keep only string theme and locale", () => {
  assert.deepEqual(parseAppearancePatch({ ok: true, client_patch: { theme: "dark", locale: "he" } }), {
    theme: "dark",
    locale: "he",
  });
  assert.deepEqual(parseAppearancePatch({ client_patch: { theme: 3 } }), {});
  assert.deepEqual(parseAppearancePatch({ ok: true, result: { hold_minutes: 5 } }), {});
});

test("set_app_theme results give a checked theme, a removal, or nothing", () => {
  const theme = {
    label: "Ocean",
    only: null,
    contrast: "normal",
    light: { "--background": "#f5efe6", "--foreground": "#102a43" },
    dark: null,
  };
  assert.deepEqual(
    parseCustomThemePatch({ ok: true, client_patch: { custom_theme: theme } }),
    theme,
  );
  assert.equal(parseCustomThemePatch('{"ok":true,"client_patch":{"custom_theme":null}}'), null);
  assert.equal(parseCustomThemePatch({ ok: true, client_patch: { theme: "dark" } }), undefined);
  assert.equal(parseCustomThemePatch({ code: "agent_settings.invalid_value" }), undefined);
  const bad = { ...theme, light: { "--background": "red;}body{display:none" } };
  assert.equal(parseCustomThemePatch({ client_patch: { custom_theme: bad } }), undefined);
});
