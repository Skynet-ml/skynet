/*
 * node --test cannot load .tsx, so this runs through jiti (hardening-verdict-bar.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, it } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import type { EdgeCaseNode } from "@/shared/types/hardening";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
// The classic JSX transform the test loader applies reads a global React.
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  MessageEvent: dom.window.MessageEvent,
  Node: dom.window.Node,
  Element: dom.window.Element,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The hardening view calls no route; any request here is a bug.
  fetch: (url: string) => Promise.reject(new Error(`unexpected request: ${url}`)),
});
after(() => dom.window.close());
const { createRoot } = await import("react-dom/client");
const { HardeningVerdictBar } = await import("./HardeningVerdictBar");
const { HardeningViewFrame, hardeningBridgeApi } = await import("./ArtifactPane");
const { BRIDGE_REQUEST } = await import("../lib/bridge-protocol");
const { FRAME_ERROR } = await import("../lib/frame-document");

const flush = () => act(async () => new Promise<void>((r) => setTimeout(r, 0)));

async function mount(node: React.ReactNode) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => root.render(node));
  return {
    host,
    render: (next: React.ReactNode) => act(async () => root.render(next)),
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

const buttons = (host: Element) => [...host.querySelectorAll<HTMLButtonElement>("button")];
const button = (host: Element, text: string) => {
  const found = buttons(host).find((b) => b.textContent === text);
  assert.ok(found, `a button reads "${text}"`);
  return found;
};

const VERDICT = { bar: "Your verdict", confirm: "Real problem", reject: "Not a problem", skip: "Skip" };
const FIX = {
  bar: "Your decision on the fix",
  approve: "Approve fix",
  reject: "Reject",
  noteLabel: "What is wrong?",
  sendNote: "Send",
  cancel: "Cancel",
};
// Physical sides would not mirror in RTL.
const PHYSICAL = /\b-?(?:ml|mr|pl|pr|left|right|text-left|text-right|border-l|border-r|rounded-l|rounded-r)-/;

void it("the verdict bar sends a verdict or a skip, and stays at the bottom with logical sides", async () => {
  const calls: string[] = [];
  const bar = (busy: boolean) => (
    <HardeningVerdictBar
      mode="verdict"
      busy={busy}
      current="confirmed"
      labels={VERDICT}
      onVerdict={(confirmed) => calls.push(`verdict:${confirmed}`)}
      onSkip={() => calls.push("skip")}
    />
  );
  const view = await mount(bar(false));
  const group = view.host.querySelector('[role="group"]');
  assert.equal(group?.getAttribute("aria-label"), "Your verdict");
  assert.match(group?.className ?? "", /\bsticky\b/);
  assert.match(group?.className ?? "", /\bbottom-0\b/);
  assert.doesNotMatch(view.host.innerHTML, PHYSICAL);
  assert.equal(button(view.host, "Real problem").getAttribute("aria-pressed"), "true");
  await act(async () => button(view.host, "Real problem").click());
  await act(async () => button(view.host, "Not a problem").click());
  await act(async () => button(view.host, "Skip").click());
  assert.deepEqual(calls, ["verdict:true", "verdict:false", "skip"]);
  await view.render(bar(true));
  assert.equal(button(view.host, "Real problem").disabled, true);
  assert.equal(button(view.host, "Not a problem").disabled, true);
  assert.equal(button(view.host, "Skip").disabled, true);
  await view.unmount();
});

void it("the fix bar keeps approve off while a check fails, and a reject asks for a note", async () => {
  const calls: Array<[boolean, string | undefined]> = [];
  const bar = (blocked: boolean) => (
    <HardeningVerdictBar
      mode="fix"
      busy={false}
      blocked={blocked}
      labels={FIX}
      onDecide={(approve, note) => calls.push([approve, note])}
    />
  );
  const view = await mount(bar(true));
  assert.doesNotMatch(view.host.innerHTML, PHYSICAL);
  assert.equal(button(view.host, "Approve fix").disabled, true);
  await view.render(bar(false));
  await act(async () => button(view.host, "Approve fix").click());
  await act(async () => button(view.host, "Reject").click());
  // No reject goes out before the note: a reject with no note ends the job.
  assert.equal(button(view.host, "Send").disabled, true);
  const note = view.host.querySelector("textarea");
  assert.ok(note);
  await act(async () => {
    const set = Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, "value")!.set!;
    set.call(note, "  The fix drops valid answers.  ");
    note.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await act(async () => button(view.host, "Send").click());
  assert.deepEqual(calls, [
    [true, undefined],
    [false, "The fix drops valid answers."],
  ]);
  await view.unmount();
});

const NODES: EdgeCaseNode[] = [
  { type: "ScoreCompare", exploit_score: 0.9, base_score: 0.2 },
  { type: "Text", text: "hello" },
  { type: "Diff", diff: "+x" },
];

void it("the hardening routes serve the session's nodes and refuse every other method", async () => {
  const api = hardeningBridgeApi(NODES);
  const page = (await api.dataRead("hardening:e1", { limit: 2, offset: 1 })) as {
    columns: string[];
    rows: Array<{ id: number; values: { type: string; node: EdgeCaseNode } }>;
    total: number;
  };
  assert.deepEqual(page.columns, ["type", "node"]);
  assert.equal(page.total, 3);
  assert.deepEqual(
    page.rows.map((r) => [r.id, r.values.type]),
    [
      [1, "Text"],
      [2, "Diff"],
    ],
  );
  assert.deepEqual(page.rows[0]?.values.node, NODES[1]);
  const refused = [
    api.writeColumns("hardening:e1", []),
    api.storageGet("hardening:e1", "k"),
    api.storageSet("hardening:e1", "k", 1),
    api.modelCall("hardening:e1", { model: "m", prompt: "p" }),
    api.modelEstimate("hardening:e1", { model: "m", prompt: "p" }),
    api.connectorCall("hardening:e1", { connector: "github", tool: "browse", args: {} }),
    api.jobStart("hardening:e1", { kind: "script", command: "true" }),
    api.jobStop("hardening:e1", "j"),
    api.jobList("hardening:e1"),
  ];
  for (const call of refused) await assert.rejects(call, { status: 403 });
  assert.equal(((await hardeningBridgeApi(null).dataRead("x", { limit: 5 })) as { total: number }).total, 0);
});

void it("a view with no page shows the catalog fallback, not a frame", () => {
  const html = renderToStaticMarkup(
    <HardeningViewFrame exploitId="e1" content={null} nodes={NODES} title="Edge" fallback={<p data-catalog />} />,
  );
  assert.match(html, /data-catalog/);
  assert.doesNotMatch(html, /<iframe/);
});

void it("the view's frame reads the session, gets no verdict method, and falls back on an error", async () => {
  const view = await mount(
    <HardeningViewFrame
      exploitId="e1"
      content="<main>The edge case</main>"
      nodes={NODES}
      title="Edge"
      fallback={<p data-catalog />}
    />,
  );
  const iframe = view.host.querySelector("iframe");
  assert.ok(iframe, "a page draws in a frame");
  assert.equal(iframe.getAttribute("sandbox"), "allow-scripts");
  assert.equal(view.host.querySelector("[data-catalog]"), null);
  const token = /,T="([^"]+)"/.exec(iframe.getAttribute("srcdoc") ?? "")?.[1];
  assert.ok(token);
  const replies: Array<{ id: string; ok: boolean; result?: unknown; error?: { code: string } }> = [];
  const frame = iframe.contentWindow!;
  Object.defineProperty(frame, "postMessage", { value: (data: (typeof replies)[number]) => replies.push(data) });
  const ask = (id: string, method: string, params: unknown = {}) =>
    act(async () => {
      window.dispatchEvent(
        new dom.window.MessageEvent("message", {
          data: { type: BRIDGE_REQUEST, token, id, method, params },
          source: frame,
        }),
      );
    });
  await ask("r1", "data.read", { limit: 10 });
  await ask("v1", "hardening.verdict", { exploit_id: "e1", confirmed: true });
  await ask("f1", "fix.approve", {});
  await ask("w1", "data.write_columns", { rows: [{ id: 0, rev: "0", values: { verdict: "confirmed" } }] });
  await ask("c1", "connectors.call", { connector: "github", tool: "browse", args: {} });
  await flush();
  const byId = (id: string) => replies.find((r) => r.id === id);
  assert.equal(byId("r1")?.ok, true);
  assert.equal((byId("r1")?.result as { total: number }).total, 3);
  assert.equal(byId("v1")?.error?.code, "unknown_method");
  assert.equal(byId("f1")?.error?.code, "unknown_method");
  assert.equal(byId("w1")?.error?.code, "forbidden");
  // A connector call gets no grant question: the view has no connector access at all.
  assert.equal(byId("c1")?.error?.code, "forbidden");
  // A page that fails in the frame is an invalid view: the user gets the catalog renderer.
  await act(async () => {
    window.dispatchEvent(
      new dom.window.MessageEvent("message", {
        data: { type: FRAME_ERROR, token, message: "boom" },
        source: frame,
      }),
    );
  });
  await flush();
  assert.ok(view.host.querySelector("[data-catalog]"));
  assert.equal(view.host.querySelector("iframe"), null);
  await view.unmount();
});
