import { test } from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";

// intake.ts reads chat modes through the "@/" alias, which node cannot resolve alone.
const chatModeUrl = new URL("../../../shared/lib/chat-mode.ts", import.meta.url).href;
const messagesStub = `data:text/javascript,${encodeURIComponent("export const msg = (k) => k;")}`;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/lib/chat-mode") return { shortCircuit: true, url: chatModeUrl };
    if (specifier === "@/shared/lib/messages") return { shortCircuit: true, url: messagesStub };
    return nextResolve(specifier, context);
  },
});

const { buildExperiencePatch, emptyIntake, parseIntakeAnswers, profileSoFar } = await import(
  "./intake.ts"
);

test("buildExperiencePatch finishes the setup with the chosen level and the answers", () => {
  const answers = { ...emptyIntake(), billing: "byok" as const, level: "expert" as const };
  const patch = buildExperiencePatch(answers);
  assert.equal(patch.level, "expert");
  assert.equal(patch.intake_completed, true);
  assert.equal((patch.intake as Record<string, unknown>).billing, "byok");
  assert.equal((patch.intake as Record<string, unknown>).version, 1);
});

test("parseIntakeAnswers round-trips stored answers and ignores a retired email cadence", () => {
  const stored = buildExperiencePatch({
    ...emptyIntake(),
    privacy: "zdr",
    spending_limit_cents: 500,
  }).intake;
  const parsed = parseIntakeAnswers(stored);
  assert.equal(parsed?.privacy, "zdr");
  assert.equal(parsed?.spending_limit_cents, 500);
  // A draft from before the notification inbox still parses; its cadence is dropped.
  const older = parseIntakeAnswers({ notifications: { cadence: "live" }, privacy: "deny" });
  assert.equal(older?.privacy, "deny");
  assert.equal(older && "notifications" in older, false);
  assert.equal(parseIntakeAnswers(null), null);
  assert.equal(parseIntakeAnswers([1]), null);
});

test("a trust answer from the old three-mode question reads as its chat mode", () => {
  assert.equal(parseIntakeAnswers({ trust: "ask" })?.trust, "supervised");
  assert.equal(parseIntakeAnswers({ trust: "auto_safe" })?.trust, "auto");
  assert.equal(parseIntakeAnswers({ trust: "yolo" })?.trust, "full_access");
  assert.equal(parseIntakeAnswers({ trust: "auto_accept_edits" })?.trust, "auto_accept_edits");
  assert.equal(parseIntakeAnswers({})?.trust, null);
  // An unknown or empty value is no answer, so the setup does not save Supervised as the user's pick.
  for (const bad of ["", "FULL_ACCESS", "toString", "unknown"]) {
    assert.equal(parseIntakeAnswers({ trust: bad })?.trust, null, bad);
  }
});

test("a stored billing answer other than an own key reads back as platform", () => {
  assert.equal(parseIntakeAnswers({ billing: "subscription" })?.billing, "platform");
  assert.equal(parseIntakeAnswers({ billing: "other" })?.billing, "platform");
});

test("the setup billing answer stays unset until the user changes it", () => {
  assert.equal(emptyIntake().setup_from_wallet, null);
  assert.equal(parseIntakeAnswers({ setup_from_wallet: false })?.setup_from_wallet, false);
  assert.equal(parseIntakeAnswers({ setup_from_wallet: "false" })?.setup_from_wallet, null);
  assert.equal("setup_from_wallet" in profileSoFar(emptyIntake(), ["billing"]), false);
  const off = { ...emptyIntake(), setup_from_wallet: false };
  assert.equal(profileSoFar(off, ["billing"]).setup_from_wallet, false);
  assert.equal("setup_from_wallet" in profileSoFar(off, []), false);
});
