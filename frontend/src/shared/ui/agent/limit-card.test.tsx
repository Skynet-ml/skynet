/*
 * node --test cannot load .tsx, so this runs through jiti. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { JSDOM } from "jsdom";
import { MotionGlobalConfig } from "motion/react";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { LimitCard, limitActions } = await import("./limit-card");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");

type CardProps = React.ComponentProps<typeof LimitCard>;
const BUY = "https://claude.ai/settings/usage?from=cc_cli_limit_message";
const base: CardProps = {
  cli: "claude",
  cliName: "Claude Code",
  title: "Claude Code reached its usage limit",
  message: "Opus 5.5 cannot answer until the limit resets.",
  bars: [
    { name: "5h", note: "resets 14:00", percent: 100, usedLabel: "100% used" },
    { name: "7d", percent: 40, usedLabel: "40% used" },
  ],
  buyUrl: BUY,
};

const render = (props: Partial<CardProps>) =>
  renderToStaticMarkup(
    <TooltipProvider>
      <LimitCard {...base} {...props} />
    </TooltipProvider>,
  );

/** The action buttons' accessible names, in document order, with a star on the primary one. */
function buttons(html: string): string[] {
  return [...html.matchAll(/<button[^>]*>/g)].map((m) => {
    const label = /aria-label="([^"]*)"/.exec(m[0])?.[1] ?? "";
    return m[0].includes("bg-[var(--tint)]") ? `*${label}` : label;
  });
}

void describe("limitActions", () => {
  void it("keeps the order lower, switch, buy, reset, and drops the missing ones", () => {
    const all = { lower: true, switch: true, buy: true, reset: true };
    assert.deepEqual(limitActions(all), ["lower", "switch", "buy", "reset"]);
    assert.deepEqual(limitActions({ ...all, lower: false, switch: false, reset: false }), ["buy"]);
    assert.deepEqual(limitActions({ lower: false, switch: false, buy: false, reset: false }), []);
  });
});

void describe("LimitCard", () => {
  void it("always offers buy more, as the primary button when there is no reset", () => {
    assert.deepEqual(buttons(render({})), ["*agent.limit.buy"]);
    const html = render({
      switchTo: { name: "Codex", onSelect: () => {} },
    });
    assert.deepEqual(buttons(html), ["agent.limit.switch", "*agent.limit.buy"]);
    assert.match(html, /grid-template-columns:repeat\(2, minmax\(0, 1fr\)\)/);
  });

  void it("offers a lower model of the same CLI first", () => {
    const html = render({
      lower: { name: "Sonnet 5.5", onSelect: () => {} },
      switchTo: { name: "Codex", onSelect: () => {} },
    });
    assert.deepEqual(buttons(html), ["agent.limit.lower", "agent.limit.switch", "*agent.limit.buy"]);
  });

  void it("makes the reset the primary button when the account has one", () => {
    const html = render({
      cli: "codex",
      cliName: "Codex",
      buyUrl: "https://chatgpt.com/settings/usage",
      switchTo: { name: "Claude Code", onSelect: () => {} },
      reset: { left: 2, onUse: async () => {} },
    });
    assert.deepEqual(buttons(html), [
      "agent.limit.switch",
      "agent.limit.buy",
      "*agent.limit.reset_tip",
    ]);
  });

  void it("has no Dismiss button", () => {
    assert.doesNotMatch(render({ reset: { left: 1, onUse: async () => {} } }), /dismiss/i);
  });

  void it("tints the card for its CLI and shows one bar for each limit", () => {
    const html = render({ cli: "codex", cliName: "Codex" });
    assert.match(html, /data-cli="codex"/);
    assert.match(html, /\[--tint:#2b2622\]/);
    assert.match(html, /dark:\[--tint:#e6dfd7\]/);
    assert.match(html, /5h · resets 14:00/);
    assert.match(html, />40% used</);
    assert.equal(html.match(/role="progressbar"/g)?.length, 2);
    assert.match(html, /aria-valuenow="100"/);
  });

  void it("keeps the message on one line", () => {
    const html = render({});
    assert.match(html, /<p tabindex="0" class="[^"]*\btruncate\b[^"]*\bwhitespace-nowrap\b/);
  });

  void it("opens the buy page outside the app, and asks before it uses a reset", async () => {
    let used = 0;
    await inDom(async ({ mount, click, labels, opened }) => {
      await mount(
        <LimitCard
          {...base}
          cli="codex"
          cliName="Codex"
          reset={{ left: 2, onUse: async () => void used++ }}
        />,
      );
      await click("agent.limit.buy");
      assert.deepEqual(opened(), [[BUY, "_blank", "noopener,noreferrer"]]);
      await click("agent.limit.reset_tip");
      assert.deepEqual(labels(), ["agent.limit.keep", "agent.limit.use"]);
      assert.equal(used, 0);
      await click("agent.limit.keep");
      assert.deepEqual(labels(), ["agent.limit.buy", "agent.limit.reset_tip"]);
      await click("agent.limit.reset_tip");
      await click("agent.limit.use");
      assert.equal(used, 1);
    });
  });
});

/** Mount nodes in a jsdom page, run the steps, then restore the DOM-free globals. */
async function inDom(
  steps: (page: {
    mount: (node: React.ReactNode) => Promise<void>;
    click: (label: string) => Promise<void>;
    labels: () => string[];
    opened: () => unknown[][];
  }) => Promise<void>,
) {
  const dom = new JSDOM("<!doctype html><html><body></body></html>", {
    url: "https://example.test/",
  });
  const domGlobals = Object.fromEntries(
    Object.getOwnPropertyNames(dom.window)
      .filter((name) => /^[A-Z]/.test(name) && (/Event$/.test(name) || !(name in globalThis)))
      .map((name) => [name, (dom.window as unknown as Record<string, unknown>)[name]]),
  );
  const added = {
    ...domGlobals,
    window: 0,
    document: 0,
    getComputedStyle: 0,
    requestAnimationFrame: 0,
    cancelAnimationFrame: 0,
    IS_REACT_ACT_ENVIRONMENT: 0,
    ResizeObserver: 0,
  };
  const saved = Object.fromEntries(
    Object.keys(added).map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]),
  );
  Object.assign(globalThis, domGlobals, {
    window: dom.window,
    document: dom.window.document,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(performance.now()), 0),
    cancelAnimationFrame: (id: number) => clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
    ResizeObserver: class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });
  const calls: unknown[][] = [];
  dom.window.open = ((...args: unknown[]) => {
    calls.push(args);
    return null;
  }) as typeof dom.window.open;
  // jsdom paints no frames, so an exit animation would never end and AnimatePresence would never swap rows.
  MotionGlobalConfig.skipAnimations = true;
  const { createRoot } = await import("react-dom/client");
  const { act } = await import("react");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const labels = () =>
    [...container.querySelectorAll("button")].map((item) => item.getAttribute("aria-label") ?? "");
  // AnimatePresence mode="wait" mounts the next row only after the old row's exit ends.
  const settle = () =>
    act(async () => {
      await new Promise((done) => setTimeout(done, 50));
    });
  try {
    await steps({
      mount: async (node) => {
        await act(async () => {
          root.render(<TooltipProvider>{node}</TooltipProvider>);
        });
      },
      click: async (label) => {
        const target = [...container.querySelectorAll("button")].find(
          (item) => item.getAttribute("aria-label") === label,
        );
        assert.ok(target, `no ${label} button in ${labels().join(", ")}`);
        await act(async () => {
          target.click();
        });
        await settle();
      },
      labels,
      opened: () => calls,
    });
  } finally {
    act(() => root.unmount());
    MotionGlobalConfig.skipAnimations = false;
    for (const [name, descriptor] of Object.entries(saved)) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete (globalThis as Record<string, unknown>)[name];
    }
  }
}
