/*
 * Checks budgetQuestion: the chat question that an artifact's budget request
 * becomes (SKY-1050). artifact-budget-card.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ArtifactBudgetRequest } from "@/features/artifacts";

// The artifacts feature index reaches a skeleton stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
const puts: Array<{ url: string; body: unknown }> = [];
let status = 200;
Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  CustomEvent: dom.window.CustomEvent,
  fetch: async (url: string, init?: RequestInit) => {
    puts.push({ url: String(url), body: init?.body ? JSON.parse(String(init.body)) : null });
    return status === 200
      ? Response.json({ cap_cents: 0, spent_cents: 0 })
      : Response.json({ detail: "no", code: "budget.insufficient" }, { status });
  },
});
// A module on the feature index reads a media query on import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");
after(() => dom.window.close());

const { budgetQuestion } = await import("./ArtifactBudgetCard");

function needed(estimate: { low_cents: number; high_cents: number; byok: boolean } | null) {
  const answers: string[] = [];
  const request: ArtifactBudgetRequest = {
    kind: "budget_needed",
    artifactId: "a1",
    defaultCapCents: 500,
    estimate,
    done: () => answers.push("done"),
  };
  return { request, answers };
}

void test("a first cap offers the default, shows the estimate and sets the cap", async () => {
  puts.length = 0;
  status = 200;
  const { request, answers } = needed({ low_cents: 1, high_cents: 3, byok: false });
  const question = budgetQuestion(request);
  assert.equal(question.id, "budget:a1");
  assert.equal(question.artifactId, "a1");
  assert.deepEqual(question.choices.map((c) => c.id), ["500"]);
  const [choice] = question.choices;
  assert.ok(choice);
  assert.match(choice.label, /\$5\.00/);
  assert.match(question.text, /\$0\.01/);
  assert.match(question.text, /\$0\.03/);
  assert.equal(await question.choose("500"), true);
  const [put] = puts;
  assert.equal(puts.length, 1);
  assert.ok(put);
  assert.match(put.url, /\/artifacts\/a1\/bridge\/budget$/);
  assert.deepEqual(put.body, { cap_cents: 500 });
  assert.deepEqual(answers, ["done"]);
});

void test("a first cap with no estimate and a BYOK first cap use their own text", () => {
  const plain = budgetQuestion(needed(null).request);
  const byok = budgetQuestion(needed({ low_cents: 0, high_cents: 0, byok: true }).request);
  assert.notEqual(plain.text, byok.text);
  assert.doesNotMatch(plain.text, /\$/);
  assert.doesNotMatch(byok.text, /\$/);
});

void test("a reached cap shows the spend and raises the cap by $5", async () => {
  puts.length = 0;
  status = 200;
  const answers: string[] = [];
  const question = budgetQuestion({
    kind: "cap_reached",
    artifactId: "a2",
    spentCents: 480,
    capCents: 500,
    done: () => answers.push("done"),
  });
  assert.match(question.text, /\$4\.80/);
  assert.deepEqual(question.choices.map((c) => c.id), ["1000"]);
  const [choice] = question.choices;
  assert.ok(choice);
  assert.match(choice.label, /\$10\.00/);
  assert.equal(await question.choose("1000"), true);
  assert.deepEqual(puts[0]?.body, { cap_cents: 1000 });
  assert.deepEqual(answers, ["done"]);
});

void test("a dismiss sets nothing and answers the request", async () => {
  puts.length = 0;
  const { request, answers } = needed(null);
  assert.equal(await budgetQuestion(request).choose(null), true);
  assert.equal(puts.length, 0);
  assert.deepEqual(answers, ["done"]);
});

void test("a failed cap keeps the card and leaves the request open", async () => {
  puts.length = 0;
  status = 409;
  const { request, answers } = needed(null);
  assert.equal(await budgetQuestion(request).choose("500"), false);
  assert.equal(puts.length, 1);
  assert.deepEqual(answers, []);
  status = 200;
});
