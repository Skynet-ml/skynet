import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";

const stub = "export const msg = (k) => k;";
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/lib/messages") {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stub)}` };
    }
    return nextResolve(specifier, context);
  },
});

const {
  CHAT_MODES,
  CHAT_MODE_DESCRIPTION,
  CHAT_MODE_HUE,
  CHAT_MODE_LABEL,
  supportedChatMode,
  availableChatModes,
  effectiveChatMode,
  knownChatMode,
  normalizeChatMode,
} = await import("./chat-mode.ts");

test("the four T3 modes run from strict to free, and Supervised is the default", () => {
  assert.deepEqual(CHAT_MODES, ["supervised", "auto_accept_edits", "auto", "full_access"]);
  assert.equal(normalizeChatMode("unknown"), "supervised");
});

test("without a review Auto is not on offer, and a chat saved in Auto runs as Supervised", () => {
  assert.deepEqual(availableChatModes(true), CHAT_MODES);
  assert.deepEqual(availableChatModes(false), ["supervised", "auto_accept_edits", "full_access"]);
  assert.equal(effectiveChatMode("auto", false), "supervised");
  assert.equal(effectiveChatMode("auto", true), "auto");
  for (const mode of availableChatModes(false)) assert.equal(effectiveChatMode(mode, false), mode);
});

test("each mode has its own color, defined in both themes", () => {
  const css = readFileSync(new URL("../../app/globals.css", import.meta.url), "utf8");
  const hues = CHAT_MODES.map((m) => CHAT_MODE_HUE[m]);
  assert.equal(new Set(hues).size, CHAT_MODES.length);
  for (const hue of hues) {
    const token = /^var\((--[\w-]+)\)$/.exec(hue)?.[1];
    assert.ok(token, hue);
    assert.equal(css.split(`${token}:`).length - 1, 2, `${token} in light and dark`);
  }
});

test("a legacy trust mode reads as its new mode; anything else reads as Supervised", () => {
  assert.equal(normalizeChatMode("ask"), "supervised");
  assert.equal(normalizeChatMode("auto_safe"), "auto");
  assert.equal(normalizeChatMode("yolo"), "full_access");
  for (const mode of CHAT_MODES) assert.equal(normalizeChatMode(mode), mode);
  for (const bad of [undefined, null, 3, "", "toString", "FULL_ACCESS"]) {
    assert.equal(normalizeChatMode(bad), "supervised", String(bad));
    assert.equal(knownChatMode(bad), null, String(bad));
  }
  assert.equal(knownChatMode("yolo"), "full_access");
});

test("every mode's label and description are in the he and en catalogs", () => {
  for (const locale of ["he", "en"]) {
    const catalog = JSON.parse(
      readFileSync(
        new URL(`../../../../i18n/locales/ui/${locale}.json`, import.meta.url),
        "utf8",
      ),
    ) as Record<string, string>;
    for (const mode of CHAT_MODES) {
      for (const key of [CHAT_MODE_LABEL[mode](), CHAT_MODE_DESCRIPTION[mode]()]) {
        assert.ok(catalog[key], `${key} is missing from ${locale}`);
      }
    }
    assert.ok(catalog["agent.mode.trigger"]?.includes("{mode}"));
  }
});

test("a mode the CLI lacks runs as the CLI's strictest mode", () => {
  assert.equal(supportedChatMode("auto", ["supervised", "full_access"]), "supervised");
  assert.equal(supportedChatMode("full_access", ["supervised", "full_access"]), "full_access");
});
