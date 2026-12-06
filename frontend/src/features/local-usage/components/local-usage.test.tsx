/*
 * node --test cannot load .tsx, so this runs through jiti (local-usage.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it, mock } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { JSDOM } from "jsdom";

import { resolveResourceMode } from "@/shared/lib/resource-mode";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import {
  SIGN_IN_POLL_MS,
  signInFrom,
  signInPollActive,
  usageTabExpands,
  type CliUsageReport,
  type CliUsageTotals,
} from "../lib/cli-usage";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { LocalCliUsageView } = await import("./LocalCliUsagePanel");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");

setClientLocale("en");

const zero: CliUsageTotals = { calls: 0, failed_calls: 0, runs: 0, input_tokens: 0, output_tokens: 0 };

const report: CliUsageReport = {
  generated_at: "2026-11-06T12:00:00+00:00",
  windows: ["5h", "7d"],
  clis: [
    {
      cli: "codex",
      last_used_at: null,
      cap: null,
      windows: { "5h": zero, "7d": zero },
      quota: { status: "unavailable", windows: [] },
    },
    {
      cli: "claude",
      last_used_at: "2026-11-06T11:00:00+00:00",
      cap: { reset_at: "2026-11-06T15:00:00+00:00", message: "limit" },
      windows: {
        "5h": { calls: 3, failed_calls: 1, runs: 2, input_tokens: 1234, output_tokens: 23 },
        "7d": { calls: 4, failed_calls: 1, runs: 2, input_tokens: 51234, output_tokens: 223 },
      },
      quota: {
        status: "ok",
        windows: [
          { window: "7d", used_percent: 22.4, resets_at: "2026-11-12T15:00:00+00:00" },
          { window: "5h", used_percent: 100, resets_at: null },
        ],
      },
    },
  ],
};

const withQuota = (cli: "claude" | "codex", quota: CliUsageReport["clis"][number]["quota"]): CliUsageReport => ({
  ...report,
  clis: report.clis.map((entry) => (entry.cli === cli ? { ...entry, quota } : entry)),
});

const render = (props: Partial<React.ComponentProps<typeof LocalCliUsageView>>) =>
  renderToStaticMarkup(
    <TooltipProvider>
      <LocalCliUsageView report={null} loading={false} failed={false} {...props} />
    </TooltipProvider>,
  );

void describe("LocalCliUsageView", () => {
  void it("shows only a percent bar for each window, session first, with no heading, totals, note or button", () => {
    const html = render({ report });
    assert.equal(html.match(/role="progressbar"/g)?.length, 2);
    assert.ok(html.indexOf("localUsage.window.5h") < html.indexOf("localUsage.window.7d"));
    assert.match(html, /localUsage\.used/);
    assert.match(html, /localUsage\.resets/);
    assert.match(html, /localUsage\.capped/);
    assert.doesNotMatch(html, /localUsage\.(title|intro|skynet|billingNote|refresh)/);
    assert.doesNotMatch(html, /<button(?![^>]*role="radio")/);
  });

  void it("toggles between Claude Code and Codex, with Claude Code first", () => {
    const html = render({ report });
    assert.match(html, /role="radiogroup"/);
    assert.ok(html.indexOf("subscription.cli.claude") < html.indexOf("subscription.cli.codex"));
    const codex = render({ report, defaultCli: "codex" });
    assert.doesNotMatch(codex, /role="progressbar"/);
    assert.match(codex, /localUsage\.unavailable/);
  });

  void it("asks the user to sign in when the backend could not refresh the sign-in", () => {
    const html = render({ report: withQuota("claude", { status: "reconnect", windows: [] }) });
    assert.match(html, /localUsage\.reconnect/);
    assert.doesNotMatch(html, /role="progressbar"/);
  });

  void it("offers an in-app sign-in button in place of the terminal command when sign-in is wired", () => {
    const html = render({
      report: withQuota("claude", { status: "reconnect", windows: [] }),
      onSignIn: () => Promise.resolve({ status: "started", url: null, seconds_left: 600 }),
    });
    assert.match(html, /localUsage\.signedOut/);
    assert.match(html, /localUsage\.signIn</);
    assert.doesNotMatch(html, /localUsage\.reconnect/);
  });

  void it("offers the sign-in button for a signed-out Codex", () => {
    const html = render({
      report: withQuota("codex", { status: "reconnect", windows: [] }),
      defaultCli: "codex",
      onSignIn: () => Promise.resolve({ status: "started", url: null, seconds_left: 600 }),
    });
    assert.match(html, /localUsage\.signIn</);
    assert.doesNotMatch(html, /localUsage\.unavailable/);
  });

  void it("lists Antigravity third and shows its sign-in line and quota", () => {
    const html = render({ report });
    assert.ok(html.indexOf("subscription.cli.codex") < html.indexOf("subscription.cli.antigravity"));
    assert.match(html, /aria-label="subscription\.cli\.antigravity"/);
    const agy: CliUsageReport = {
      ...report,
      clis: [
        ...report.clis,
        {
          cli: "antigravity",
          last_used_at: null,
          cap: null,
          windows: { "5h": zero, "7d": zero },
          quota: { status: "reconnect", windows: [] },
        },
      ],
    };
    const signedOut = render({ report: agy, defaultCli: "antigravity" });
    assert.match(signedOut, /localUsage\.reconnect/);
    // agy's sign-in screen needs a real terminal, so it never gets the button.
    const wired = render({
      report: agy,
      defaultCli: "antigravity",
      onSignIn: () => Promise.resolve({ status: "started", url: null, seconds_left: 600 }),
    });
    assert.match(wired, /localUsage\.reconnect/);
    assert.doesNotMatch(wired, /localUsage\.signIn</);
    const ok = render({
      report: {
        ...agy,
        clis: agy.clis.map((entry) =>
          entry.cli === "antigravity"
            ? { ...entry, quota: { status: "ok", windows: [{ window: "5h", used_percent: 40, resets_at: null }] } }
            : entry,
        ),
      },
      defaultCli: "antigravity",
    });
    assert.equal(ok.match(/role="progressbar"/g)?.length, 1);
  });

  void it("says so when the CLI reports no window", () => {
    assert.match(render({ report: withQuota("claude", { status: "ok", windows: [] }) }), /localUsage\.noWindows/);
  });

  void it("gives the sign-in line without a Refresh step in the UI catalogs", () => {
    const ui = new URL("../../../../../i18n/locales/ui/", import.meta.url);
    const text = (locale: string) =>
      (JSON.parse(readFileSync(new URL(`${locale}.json`, ui), "utf8")) as Record<string, string>)[
        "localUsage.reconnect"
      ] ?? "";
    assert.match(text("en"), /signed out/);
    assert.doesNotMatch(text("en"), /Refresh/);
    // he.json is the base catalog, so the key must be translated there too.
    assert.ok(text("he"));
    assert.notEqual(text("he"), text("en"));
  });

  void it("shows the CLI toggle as icons, with each CLI name for screen readers", () => {
    const html = render({ report });
    assert.match(html, /aria-label="subscription\.cli\.claude"/);
    assert.match(html, /aria-label="subscription\.cli\.codex"/);
    assert.doesNotMatch(html, /<span class="truncate">subscription\.cli/);
  });

  void it("puts the signed-in account behind an info icon, not in the page text", () => {
    const html = render({
      report: withQuota("claude", {
        status: "ok",
        windows: [],
        account: { email: "dev@example.com", plan: "Claude Max" },
      }),
    });
    assert.match(html, /aria-label="localUsage\.accountInfo"/);
    assert.doesNotMatch(html, /dev@example\.com|Claude Max/);
    assert.doesNotMatch(render({ report }), /localUsage\.accountInfo/);
  });

  void it("shows the same model and product sections for both CLIs, and credits only for Codex", () => {
    const credits = { balance: null, resets_available: null, resets_expire_at: null };
    const claude = render({
      report: withQuota("claude", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 100, resets_at: "2026-11-12T15:00:00+00:00" }],
        models: [{ name: "Opus", used_percent: 12, resets_at: null }],
        products: [{ name: "Claude Code", percent: 99 }],
        credits: { ...credits, balance: 3 },
      }),
    });
    assert.doesNotMatch(claude, /localUsage\.limitHit/);
    assert.match(claude, /Opus/);
    assert.match(claude, /localUsage\.products/);
    assert.match(claude, /Claude Code/);
    assert.doesNotMatch(claude, /localUsage\.(extras|creditsLeft|reset\.)/);
    const codex = render({
      defaultCli: "codex",
      report: withQuota("codex", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 40, resets_at: null }],
        credits: { balance: 12.5, resets_available: 2, resets_expire_at: "2026-12-01T00:00:00+00:00" },
      }),
    });
    assert.doesNotMatch(codex, /localUsage\.products/);
    assert.match(codex, /localUsage\.extras/);
    assert.match(codex, /localUsage\.creditsLeft/);
    assert.match(codex, />13</);
    assert.match(codex, /localUsage\.reset\.count/);
    // The note never names an expiry date, even when the CLI reports one.
    assert.match(codex, /localUsage\.reset\.note/);
    // Without a reset action, for example in a test or a read-only view, no button shows.
    assert.doesNotMatch(codex, /localUsage\.reset\.use/);
  });

  void it("offers the Codex reset as an icon button named for screen readers", () => {
    const onCodexReset = async () => "reset" as const;
    const html = render({
      defaultCli: "codex",
      report: withQuota("codex", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 100, resets_at: null }],
        credits: { balance: null, resets_available: 1, resets_expire_at: null },
      }),
      onCodexReset,
    });
    assert.match(html, /data-size="icon-sm"[^>]*aria-label="localUsage\.reset\.use"|aria-label="localUsage\.reset\.use"[^>]*data-size="icon-sm"/);
    assert.match(html, /localUsage\.reset\.note/);
    const none = render({
      defaultCli: "codex",
      report: withQuota("codex", {
        status: "ok",
        windows: [],
        credits: { balance: 4, resets_available: 0, resets_expire_at: null },
      }),
      onCodexReset,
    });
    assert.doesNotMatch(none, /localUsage\.reset\./);
  });

  void it("shows loading before the first report", () => {
    const html = render({ loading: true });
    assert.match(html, /localUsage\.loading/);
    assert.match(html, /agent-shimmer-text/);
  });

  void it("shows an error row when the load fails", () => {
    assert.match(render({ failed: true }), /localUsage\.loadFailed/);
  });
});

void describe("signInPollActive", () => {
  const signedOut = withQuota("claude", { status: "reconnect", windows: [] });
  const signIn = signInFrom("claude", { seconds_left: 600 }, 1_000);

  void it("polls every 3 s while the CLI that signs in still reports signed out", () => {
    assert.equal(SIGN_IN_POLL_MS, 3_000);
    assert.equal(signInPollActive(signedOut, signIn, 1_000), true);
    assert.equal(signInPollActive(signedOut, signIn, 1_000 + 600_000 - 1), true);
  });

  void it("stops when the status becomes ok", () => {
    assert.equal(signInPollActive(withQuota("claude", { status: "ok", windows: [] }), signIn, 1_000), false);
  });

  void it("stops when the backend stops the sign-in", () => {
    assert.equal(signInPollActive(signedOut, signIn, 1_000 + 600_000), false);
  });

  void it("stops at the first sign-in's end after a second click, which gets the time left", () => {
    const again = signInFrom("claude", { seconds_left: 100 }, 500_000);
    assert.equal(signInPollActive(signedOut, again, 599_999), true);
    assert.equal(signInPollActive(signedOut, again, 600_000), false);
  });

  void it("does not poll with no report, or for another CLI's sign-in", () => {
    assert.equal(signInPollActive(null, signIn, 1_000), false);
    assert.equal(signInPollActive(signedOut, signInFrom("codex", { seconds_left: 600 }, 1_000), 1_000), false);
  });
});

void describe("usageTabExpands", () => {
  void it("lets the Usage tab grow on a linked Mac that works on the web account, the default pick", () => {
    assert.equal(usageTabExpands(resolveResourceMode(null, true, true)), true);
    assert.equal(usageTabExpands(resolveResourceMode("hosted", true, true)), true);
  });

  void it("keeps the Usage tab small where it shows only this Mac's CLI panel", () => {
    assert.equal(usageTabExpands(resolveResourceMode("local", true, true)), false);
    assert.equal(usageTabExpands(resolveResourceMode(null, true, false)), false);
  });
});

void describe("SignIn waiting note", () => {
  void it("goes away when the backend stops the first sign-in, also after a second click", async () => {
    const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      HTMLElement: dom.window.HTMLElement,
      Node: dom.window.Node,
      Event: dom.window.Event,
      MouseEvent: dom.window.MouseEvent,
      IS_REACT_ACT_ENVIRONMENT: true,
      ResizeObserver: class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    });
    const { createRoot } = await import("react-dom/client");
    const { act } = await import("react");
    mock.timers.enable({ apis: ["setTimeout", "Date"], now: 0 });
    // Like the backend: the first click starts a 600 s sign-in, and a later click gets its time left.
    let endsAt: number | null = null;
    const onSignIn = () => {
      endsAt ??= Date.now() + 600_000;
      return Promise.resolve({
        status: "started" as const,
        url: "https://example.test/login",
        seconds_left: (endsAt - Date.now()) / 1_000,
      });
    };
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    const click = async () => {
      const button = [...container.querySelectorAll("button")].find((item) => item.textContent === "localUsage.signIn");
      assert.ok(button);
      await act(async () => {
        button.click();
      });
    };
    const tick = async (ms: number) => {
      await act(async () => {
        mock.timers.tick(ms);
      });
    };
    try {
      await act(async () => {
        root.render(
          <TooltipProvider>
            <LocalCliUsageView
              report={withQuota("claude", { status: "reconnect", windows: [] })}
              loading={false}
              failed={false}
              onSignIn={onSignIn}
            />
          </TooltipProvider>,
        );
      });
      await click();
      assert.match(container.innerHTML, /localUsage\.signInWaiting/);
      await tick(500_000);
      await click();
      await tick(99_999);
      assert.match(container.innerHTML, /localUsage\.signInWaiting/);
      await tick(1);
      assert.doesNotMatch(container.innerHTML, /localUsage\.signInWaiting/);
      assert.doesNotMatch(container.innerHTML, /localUsage\.signInLink/);
    } finally {
      act(() => root.unmount());
      mock.timers.reset();
    }
  });
});

void describe("useLocalCliUsage", () => {
  void it("shows the last report at once, not loading, when the panel mounts again", async () => {
    const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
    Object.assign(dom.window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      HTMLElement: dom.window.HTMLElement,
      Node: dom.window.Node,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const { createRoot } = await import("react-dom/client");
    const { act } = await import("react");
    const { useLocalCliUsage } = await import("../hooks/use-local-cli-usage");
    const realFetch = globalThis.fetch;
    let answer: (value: Response) => void = () => {};
    globalThis.fetch = () =>
      new Promise<Response>((resolve) => {
        answer = resolve;
      });
    const renders: Array<{ report: CliUsageReport | null; loading: boolean }> = [];
    function Probe() {
      const { report: current, loading } = useLocalCliUsage();
      renders.push({ report: current, loading });
      return null;
    }
    let root: ReturnType<typeof createRoot> | null = null;
    const mount = async () => {
      const container = document.createElement("div");
      document.body.append(container);
      root = createRoot(container);
      await act(async () => {
        root?.render(<Probe />);
      });
    };
    // The hook's poll interval keeps the process alive until the panel unmounts.
    const unmount = () => {
      act(() => root?.unmount());
      root = null;
    };
    try {
      await mount();
      assert.deepEqual(renders[0], { report: null, loading: true });
      await act(async () => {
        answer(new Response(JSON.stringify(report), { status: 200 }));
      });
      assert.deepEqual(renders.at(-1), { report, loading: false });
      unmount();
      renders.length = 0;
      await mount();
      assert.deepEqual(renders[0], { report, loading: false });
    } finally {
      unmount();
      globalThis.fetch = realFetch;
    }
  });
});
