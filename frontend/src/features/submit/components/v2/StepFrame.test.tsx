import assert from "node:assert/strict";
import { it } from "node:test";
import * as React from "react";
import { createRoot } from "react-dom/client";

(globalThis as { React?: typeof React }).React = React;
globalThis.fetch = ((input: RequestInfo | URL) =>
  Promise.reject(new Error(`unexpected request: ${String(input)}`))) as typeof fetch;
const { HardenMetricScreen } = await import("./HardenMetricScreen");
const { StepFrame } = await import("./StepFrame");
const { JSDOM } = await import("jsdom");

void it("opens the drawer inside the wizard and its inert scope, outside the blurred card", async () => {
  const dom = new JSDOM("<div id='wizard'><div id='steps' inert></div></div>", { url: "https://app.test" });
  Object.assign(globalThis, { window: dom.window, document: dom.window.document, IS_REACT_ACT_ENVIRONMENT: true });
  const session = { index: 1, brief: "B", status: "done", transcript: [{ role: "assistant", content: "", toolCalls: [], model: null }], error: null };
  const exploit = { id: "c1", kind: "case", label: "exploit", confidence: 0.9, reason: "", unsure: false, patch_diff: "", why_md: "", user_verdict: null, session: 1 };
  const job = {
    id: "job-1", status: "waiting_review", round: 1, rounds: 3, round_cap_usd: 1, reserved_usd: 3, spent_usd: 0,
    place: "hosted", attacker_model: "a", judge_model: "j", view: "black_box", preflight_failures: [],
    rounds_detail: [{ index: 1, status: "waiting_review", exploits: [exploit], fix: null, briefs: ["B"], sessions: [session] }],
    suite_count: 0, fixed_count: 0, error: null, parallel_sessions: 2,
  };
  const hardening = { job, loading: false, busy: false, hasScorer: true, start: async () => {}, verdict: async () => {}, decideFix: async () => {}, stop: async () => {}, retry: async () => {} };
  const root = createRoot(document.getElementById("steps")!);
  try {
    await React.act(async () =>
      root.render(
        <StepFrame title="Q">
          <HardenMetricScreen active guided={false} onBack={() => {}} hardening={hardening as never} reflectionModel={null} />
        </StepFrame>,
      ),
    );
    const open = [...document.querySelectorAll<HTMLButtonElement>("button")].find((b) =>
      b.textContent?.startsWith("submit.v2.harden.drawer.to_review"),
    )!;
    await React.act(async () => open.click());
    const drawer = document.querySelector('[role="dialog"]');
    assert.ok(drawer, "the drawer opens");
    assert.ok(drawer.closest("#wizard"), "inside the wizard root");
    assert.equal(drawer.closest("[inert]")?.id, "steps", "inside the inert scope");
    assert.equal(drawer.closest(".backdrop-blur-xl"), null, "outside the blurred card");
  } finally {
    await React.act(async () => root.unmount());
  }
});
