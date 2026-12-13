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
import type { CliProvider } from "@/shared/lib/cli-providers";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import { resetLogoutsForTests } from "../lib/logout-store";
import {
  SIGN_IN_POLL_MS,
  afterSignOut,
  markSignedOut,
  signInFrom,
  signInPollActive,
  usageTabExpands,
  type CliUpdateProgress,
  type CliUsageReport,
  type CliUsageTotals,
} from "../lib/cli-usage";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
// Radix picks its layout effect when it loads and skips it with no document, so a
// dialog could never open in the DOM tests below. Show it a document for the import only.
(globalThis as { document?: unknown }).document = new JSDOM("").window.document;
const { LocalCliUsagePanel, LocalCliUsageView } = await import("./LocalCliUsagePanel");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
delete (globalThis as { document?: unknown }).document;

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
    // The only buttons are the CLI toggle and the account info icon.
    assert.doesNotMatch(
      html,
      /<button(?![^>]*(role="radio"|aria-label="localUsage\.accountInfo"))/,
    );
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
    assert.match(html, /aria-label="localUsage\.signIn"/);
    assert.doesNotMatch(html, /localUsage\.reconnect/);
  });

  void it("offers the sign-in button for a signed-out Codex", () => {
    const html = render({
      report: withQuota("codex", { status: "reconnect", windows: [] }),
      defaultCli: "codex",
      onSignIn: () => Promise.resolve({ status: "started", url: null, seconds_left: 600 }),
    });
    assert.match(html, /aria-label="localUsage\.signIn"/);
    assert.doesNotMatch(html, /localUsage\.unavailable/);
  });

  void it("shows the same account row with sign-in or sign-out in every CLI tab", () => {
    const wiring = {
      onSignIn: () => Promise.resolve({ status: "started" as const, url: null, seconds_left: 600 }),
      onSignOut: () => Promise.resolve("signed_out" as const),
    };
    for (const cli of ["claude", "codex", "antigravity"] as const) {
      const entry = (status: "ok" | "reconnect"): CliUsageReport => ({
        ...report,
        clis: [
          {
            cli,
            last_used_at: null,
            cap: null,
            windows: { "5h": zero, "7d": zero },
            quota: { status, windows: [] },
          },
        ],
      });
      const signedIn = render({ report: entry("ok"), defaultCli: cli, ...wiring });
      assert.doesNotMatch(signedIn, /--success/);
      assert.match(signedIn, /aria-label="localUsage\.signOut"/);
      assert.doesNotMatch(signedIn, /aria-label="localUsage\.signIn"/);
      const signedOut = render({ report: entry("reconnect"), defaultCli: cli, ...wiring });
      assert.match(signedOut, /localUsage\.signedOut/);
      assert.match(signedOut, /aria-label="localUsage\.signIn"/);
      assert.doesNotMatch(signedOut, /aria-label="localUsage\.signOut"/);
    }
  });

  void it("shows no sign-out button when sign-out is not wired, or the status is unknown", () => {
    assert.doesNotMatch(render({ report }), /aria-label="localUsage\.signOut"/);
    const unknown = render({
      report,
      defaultCli: "codex",
      onSignOut: () => Promise.resolve("signed_out" as const),
    });
    assert.doesNotMatch(unknown, /aria-label="localUsage\.signOut"/);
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
    // agy signs in through its ACP server, so it gets the same button as the other CLIs.
    const wired = render({
      report: agy,
      defaultCli: "antigravity",
      onSignIn: () => Promise.resolve({ status: "started", url: null, seconds_left: 600 }),
    });
    assert.match(wired, /localUsage\.signedOut/);
    assert.match(wired, /aria-label="localUsage\.signIn"/);
    assert.doesNotMatch(wired, /localUsage\.reconnect/);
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
    // A CLI that does not report its account, such as agy, still gets the icon.
    const agy: CliUsageReport["clis"][number] = {
      cli: "antigravity",
      last_used_at: null,
      cap: null,
      windows: { "5h": zero, "7d": zero },
      quota: { status: "ok", windows: [] },
    };
    const agyHtml = render({ report: { ...report, clis: [agy] }, defaultCli: "antigravity" });
    assert.match(agyHtml, /aria-label="localUsage\.accountInfo"/);
    assert.doesNotMatch(render({ report: null }), /localUsage\.accountInfo/);
    // A signed-out CLI has no account to describe.
    assert.doesNotMatch(
      render({ report: withQuota("claude", { status: "reconnect", windows: [] }) }),
      /localUsage\.accountInfo/,
    );
  });

  void it("shows the same model and product sections for both CLIs, and credits only for Codex", () => {
    const credits = { balance: null, resets_available: null, resets_expire_at: null };
    const claude = render({
      report: withQuota("claude", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 100, resets_at: "2026-11-12T15:00:00+00:00" }],
        models: [
          { name: "Opus", used_percent: 12, resets_at: null },
          { name: "Claude and GPT models", used_percent: 0, resets_at: null },
        ],
        products: [{ name: "Claude Code", percent: 99 }],
        credits: { ...credits, balance: 3 },
      }),
    });
    assert.doesNotMatch(claude, /localUsage\.limitHit/);
    assert.match(claude, /Opus/);
    assert.match(claude, /localUsage\.products/);
    assert.match(claude, /Claude Code/);
    // A product row starts with a mark; a model row of one lab has none.
    assert.match(claude, /<\/svg>(<\/(span|div)>)*<span class="truncate">Claude Code</);
    assert.match(claude, /<p class="[^"]*"><span class="truncate">Opus</);
    // The Claude and GPT group reads "Other models", under a mark split between the two labs.
    assert.doesNotMatch(claude, /Claude and GPT models/);
    assert.match(claude, /<title>Claude<\/title>.*<title>OpenAI<\/title>.*<span class="truncate">localUsage\.otherModels</);
    assert.doesNotMatch(claude, /localUsage\.(extras|creditsLeft|reset\.)/);
    const codex = render({
      defaultCli: "codex",
      report: withQuota("codex", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 40, resets_at: null }],
        credits: { balance: 12.5, resets_available: 2, resets_expire_at: "2026-12-01T00:00:00+00:00" },
        resets: { left: 2, expires_at: "2026-12-01T00:00:00+00:00", can_use: true },
      }),
    });
    assert.doesNotMatch(codex, /localUsage\.products/);
    assert.match(codex, /localUsage\.extras/);
    assert.match(codex, /localUsage\.creditsLeft/);
    assert.match(codex, />13</);
    assert.match(codex, /localUsage\.reset\.count/);
    // The rows carry no hint lines under their labels.
    assert.doesNotMatch(codex, /localUsage\.(creditsNote|reset\.note)/);
    // Without a reset action, for example in a test or a read-only view, no button shows.
    assert.doesNotMatch(codex, /localUsage\.reset\.use/);
  });

  void it("offers the Codex reset as an icon button named for screen readers", () => {
    const onReset = async () => "reset" as const;
    const html = render({
      defaultCli: "codex",
      report: withQuota("codex", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 100, resets_at: null }],
        credits: { balance: null, resets_available: 1, resets_expire_at: null },
        resets: { left: 1, expires_at: null, can_use: true },
      }),
      onReset,
    });
    assert.match(html, /data-size="icon-sm"[^>]*aria-label="localUsage\.reset\.use"|aria-label="localUsage\.reset\.use"[^>]*data-size="icon-sm"/);
    const none = render({
      defaultCli: "codex",
      report: withQuota("codex", {
        status: "ok",
        windows: [],
        credits: { balance: 4, resets_available: 0, resets_expire_at: null },
        resets: null,
      }),
      onReset,
    });
    assert.doesNotMatch(none, /localUsage\.reset\./);
  });

  void it("shows Claude's limit resets, with the button only when a reset can clear a limit now", () => {
    const onReset = async () => "reset" as const;
    const claude = (can_use: boolean) =>
      render({
        report: withQuota("claude", {
          status: "ok",
          windows: [{ window: "5h", used_percent: 100, resets_at: null }],
          resets: { left: 3, expires_at: null, can_use },
        }),
        onReset,
      });
    const usable = claude(true);
    assert.match(usable, /localUsage\.extras/);
    assert.match(usable, /localUsage\.reset\.count/);
    assert.match(usable, /aria-label="localUsage\.reset\.use"/);
    // Credits are Codex's own, so Claude shows no balance row.
    assert.doesNotMatch(usable, /localUsage\.creditsLeft/);
    const waiting = claude(false);
    assert.match(waiting, /localUsage\.reset\.count/);
    assert.doesNotMatch(waiting, /aria-label="localUsage\.reset\.use"/);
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

void describe("afterSignOut", () => {
  const claude = signInFrom("claude", { seconds_left: 600 }, 1_000);

  void it("keeps the sign-in of another CLI, so its fast poll goes on", () => {
    assert.equal(afterSignOut(claude, "codex"), claude);
  });

  void it("clears the sign-in of the CLI that signs out", () => {
    assert.equal(afterSignOut(claude, "claude"), null);
    assert.equal(afterSignOut(null, "claude"), null);
  });
});

void describe("markSignedOut", () => {
  void it("shows only the CLI that signed out as signed out", () => {
    const next = markSignedOut(report, "claude");
    const claude = next?.clis.find((item) => item.cli === "claude");
    assert.deepEqual(claude?.quota, { status: "reconnect", windows: [] });
    for (const item of next?.clis ?? []) {
      if (item.cli !== "claude")
        assert.equal(
          item,
          report.clis.find((other) => other.cli === item.cli),
        );
    }
  });

  void it("keeps no report as no report", () => {
    assert.equal(markSignedOut(null, "claude"), null);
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
      const button = [...container.querySelectorAll("button")].find(
        (item) => item.getAttribute("aria-label") === "localUsage.signIn",
      );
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

type ViewProps = Partial<React.ComponentProps<typeof LocalCliUsageView>>;
/** Mount the view in a jsdom page, run the steps, then restore the DOM-free globals. */
const inDom = async (
  steps: (page: {
    show: (props: ViewProps) => Promise<void>;
    mount: (node: React.ReactNode) => Promise<void>;
    click: (text: string) => Promise<void>;
    container: HTMLElement;
  }) => Promise<void>,
) => {
  const dom = new JSDOM("<!doctype html><html><body></body></html>", {
    url: "https://example.test/",
  });
  // Radix's focus trap and dismiss layer need the DOM classes and helpers, not only document.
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
    IS_REACT_ACT_ENVIRONMENT: true,
    ResizeObserver: class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });
  const { createRoot } = await import("react-dom/client");
  const { act } = await import("react");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await steps({
      container,
      show: (props) =>
        act(async () => {
          root.render(
            <TooltipProvider>
              <LocalCliUsageView report={report} loading={false} failed={false} {...props} />
            </TooltipProvider>,
          );
        }),
      mount: (node) =>
        act(async () => {
          root.render(<TooltipProvider>{node}</TooltipProvider>);
        }),
      click: async (text) => {
        const target = [...document.querySelectorAll("button")].find(
          (item) => item.textContent === text || item.getAttribute("aria-label") === text,
        );
        assert.ok(target, `no ${text} button`);
        await act(async () => {
          (target as HTMLElement).click();
        });
      },
    });
  } finally {
    act(() => root.unmount());
    // Later tests must run without a DOM, as they did before this one.
    for (const [name, descriptor] of Object.entries(saved)) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete (globalThis as Record<string, unknown>)[name];
    }
  }
};

void describe("Sign out", () => {
  void it("signs out at once, with no dialog, and names the terminal command when it fails", async () => {
    const calls: string[] = [];
    const onSignOut = (cli: string) => {
      calls.push(cli);
      return Promise.resolve("error" as const);
    };
    await inDom(async ({ show, click, container }) => {
      await show({ onSignOut });
      await click("localUsage.signOut");
      assert.deepEqual(calls, ["claude"]);
      assert.equal(document.querySelector('[role="dialog"]'), null);
      assert.match(container.innerHTML, /localUsage\.signOutFailed(?!Tui)/);
      assert.doesNotMatch(container.innerHTML, /signOutFailedTui/);
    });
  });

  void it("drops the failed sign-out note once the account state changes", async () => {
    const signedOut = withQuota("claude", { status: "reconnect", windows: [] });
    const onSignOut = () => Promise.resolve("error" as const);
    const onSignIn = () =>
      Promise.resolve({ status: "error" as const, url: null, seconds_left: null });
    await inDom(async ({ show, click, container }) => {
      await show({ onSignOut, onSignIn });
      await click("localUsage.signOut");
      assert.match(container.innerHTML, /localUsage\.signOutFailed/);
      await show({ report: signedOut, onSignOut, onSignIn });
      await show({ onSignOut, onSignIn });
      assert.doesNotMatch(container.innerHTML, /localUsage\.signOutFailed/);
    });
  });

  void it("keeps a failed sign-out note on its own CLI tab", async () => {
    await inDom(async ({ show, click, container }) => {
      await show({
        report: withQuota("codex", { status: "ok", windows: [] }),
        onSignOut: () => Promise.resolve("error" as const),
      });
      await click("localUsage.signOut");
      assert.match(container.innerHTML, /localUsage\.signOutFailed/);
      await click("Codex");
      assert.doesNotMatch(container.innerHTML, /localUsage\.signOutFailed/);
      assert.ok(
        container.querySelector('[aria-label="localUsage.signOut"]'),
        "Codex shows its own sign-out button",
      );
    });
  });

  // The view's own note. The panel's shared note shows a late failure: see "shows a late failed logout ...".
  void it("drops a late sign-out result after the user leaves the tab and comes back", async () => {
    let finish: (status: "error") => void = () => {};
    const calls: string[] = [];
    const onSignOut = (cli: string) => {
      calls.push(cli);
      return new Promise<"error">((resolve) => {
        finish = resolve;
      });
    };
    await inDom(async ({ show, click, container }) => {
      await show({ report: withQuota("codex", { status: "ok", windows: [] }), onSignOut });
      await click("localUsage.signOut");
      await click("Codex");
      await click("Claude Code");
      const button = container.querySelector('[aria-label="localUsage.signOut"]');
      assert.ok(button?.hasAttribute("disabled"), "the running sign-out keeps its CLI busy");
      await React.act(async () => finish("error"));
      assert.deepEqual(calls, ["claude"]);
      assert.doesNotMatch(container.innerHTML, /localUsage\.signOutFailed/);
      assert.ok(
        !container.querySelector('[aria-label="localUsage.signOut"]')?.hasAttribute("disabled"),
      );
    });
  });

  void it("drops a late sign-in result after the user leaves the tab and comes back", async () => {
    type Login = { status: "error"; url: null; seconds_left: null };
    let finish: (result: Login) => void = () => {};
    const onSignIn = () =>
      new Promise<Login>((resolve) => {
        finish = resolve;
      });
    await inDom(async ({ show, click, container }) => {
      await show({ report: withQuota("claude", { status: "reconnect", windows: [] }), onSignIn });
      await click("localUsage.signIn");
      await click("Codex");
      await click("Claude Code");
      await React.act(async () => finish({ status: "error", url: null, seconds_left: null }));
      assert.doesNotMatch(container.innerHTML, /localUsage\.signInFailed/);
      assert.ok(
        !container.querySelector('[aria-label="localUsage.signIn"]')?.hasAttribute("disabled"),
      );
    });
  });

  void it("names no sign-out command for agy, which has none", async () => {
    const agy: CliUsageReport["clis"][number] = {
      cli: "antigravity",
      last_used_at: null,
      cap: null,
      windows: { "5h": zero, "7d": zero },
      quota: { status: "ok", windows: [] },
    };
    await inDom(async ({ show, click, container }) => {
      await show({
        report: { ...report, clis: [agy] },
        defaultCli: "antigravity",
        onSignOut: () => Promise.resolve("error" as const),
      });
      await click("localUsage.signOut");
      assert.match(container.innerHTML, /localUsage\.signOutFailedTui/);
    });
  });
});

void describe("useLocalCliUsage", () => {
  void it("shows the last report at once, not loading, when the panel mounts again", async () => {
    const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
    Object.assign(dom.window, {
      __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true },
    });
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

// Last in the file: the panel's reads set the hook's shared last report, which the test above expects empty.
void describe("LocalCliUsagePanel sign-out", () => {
  type Page = {
    click: (text: string) => Promise<void>;
    container: HTMLElement;
    /** Start a usage read now, as a window focus does. */
    readNow: () => Promise<void>;
    /** Keep the next usage reads open until `releaseReads`. */
    holdReads: () => void;
    releaseReads: () => Promise<void>;
    /** Answer the logout of `which` (default: the panel's CLI). */
    answerLogout: (status: "signed_out" | "error", which?: CliProvider) => Promise<void>;
    /** Close the panel and open it again on the same tab, as reopening Settings does. */
    remount: () => Promise<void>;
  };

  /** Mount the panel on `cli`'s tab against a fake backend whose logout answers only when the test says so. */
  const withPanel = async (cli: CliProvider, steps: (page: Page) => Promise<void>) => {
    const realFetch = globalThis.fetch;
    // Every CLI starts signed in, so each one shows a sign-out button.
    let usage: CliUsageReport = {
      ...report,
      clis: (["claude", "codex", "antigravity"] as const).map((item) => ({
        last_used_at: null,
        cap: null,
        windows: { "5h": zero, "7d": zero },
        cli: item,
        quota: { status: "ok", windows: [] },
      })),
    };
    const answers = new Map<string, (value: Response) => void>();
    let held: Array<() => void> | null = null;
    globalThis.fetch = (input: RequestInfo | URL) => {
      const logout = /\/([a-z]+)\/logout$/.exec(String(input));
      if (logout) {
        return new Promise<Response>((resolve) => {
          answers.set(logout[1]!, resolve);
        });
      }
      // A read answers with the backend state at its start, as the real backend does.
      const body = JSON.stringify(usage);
      const queue = held;
      if (queue === null) return Promise.resolve(new Response(body, { status: 200 }));
      return new Promise<Response>((resolve) => {
        queue.push(() => resolve(new Response(body, { status: 200 })));
      });
    };
    try {
      await inDom(async ({ mount, click, container }) => {
        Object.assign(window, {
          __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true },
        });
        Object.defineProperty(document, "visibilityState", {
          configurable: true,
          get: () => "visible",
        });
        const { act } = await import("react");
        const open = async () => {
          await mount(<LocalCliUsagePanel />);
          await act(async () => {});
          await click(`subscription.cli.${cli}`);
        };
        await open();
        await steps({
          click,
          container,
          readNow: () =>
            act(async () => {
              window.dispatchEvent(new window.Event("focus"));
            }),
          holdReads: () => {
            held = [];
          },
          releaseReads: async () => {
            const queue = held ?? [];
            held = null;
            await act(async () => {
              for (const release of queue) release();
            });
          },
          answerLogout: async (status, which = cli) => {
            // The backend reports the sign-out only once the logout command ends.
            if (status === "signed_out") usage = markSignedOut(usage, which) ?? usage;
            const answer = answers.get(which);
            assert.ok(answer, `no ${which} logout runs`);
            answers.delete(which);
            await act(async () => {
              answer(new Response(JSON.stringify({ status }), { status: 200 }));
            });
            await act(async () => {});
          },
          remount: async () => {
            await mount(<span />);
            await open();
          },
        });
      });
    } finally {
      globalThis.fetch = realFetch;
      resetLogoutsForTests();
    }
  };

  for (const cli of ["claude", "codex", "antigravity"] as const) {
    void it(`shows the ${cli} sign-out from the click until the read after the logout`, async () => {
      await withPanel(
        cli,
        async ({ click, container, readNow, holdReads, releaseReads, answerLogout }) => {
          assert.doesNotMatch(container.innerHTML, /localUsage\.signedOut/);
          await click("localUsage.signOut");
          assert.match(container.innerHTML, /localUsage\.signedOut/);
          // This read still sees the CLI signed in, because the logout runs.
          await readNow();
          assert.match(container.innerHTML, /localUsage\.signedOut/);
          // The last read is from during the logout, and the fresh read is still open.
          holdReads();
          await answerLogout("signed_out");
          assert.match(container.innerHTML, /localUsage\.signedOut/);
          await releaseReads();
          assert.match(container.innerHTML, /localUsage\.signedOut/);
          assert.doesNotMatch(container.innerHTML, /localUsage\.signOutFailed/);
        },
      );
    });

    void it(`shows ${cli} signed in again with the failure note when the logout fails`, async () => {
      await withPanel(cli, async ({ click, container, readNow, holdReads, answerLogout }) => {
        await click("localUsage.signOut");
        await readNow();
        assert.match(container.innerHTML, /localUsage\.signedOut/);
        holdReads();
        await answerLogout("error");
        assert.doesNotMatch(container.innerHTML, /localUsage\.signedOut/);
        // Claude and Codex name their logout command; Antigravity has none, so it names its sign-in.
        assert.match(
          container.innerHTML,
          cli === "antigravity"
            ? /localUsage\.signOutFailedTui/
            : /localUsage\.signOutFailed(?!Tui)/,
        );
        assert.ok(
          container.querySelector('[aria-label="localUsage.signOut"]'),
          "the sign-out button is back",
        );
      });
    });
  }

  void it("keeps the sign-out in a panel that opens again during the logout", async () => {
    await withPanel("codex", async ({ click, container, readNow, remount, answerLogout }) => {
      await click("localUsage.signOut");
      await remount();
      assert.match(container.innerHTML, /localUsage\.signedOut/);
      const signInButton = () => container.querySelector<HTMLButtonElement>('[aria-label="localUsage.signIn"]');
      assert.equal(signInButton()?.disabled, true, "no sign-in may start while the logout runs");
      await readNow();
      assert.match(container.innerHTML, /localUsage\.signedOut/);
      await answerLogout("signed_out");
      assert.match(container.innerHTML, /localUsage\.signedOut/);
      assert.doesNotMatch(container.innerHTML, /localUsage\.signOutFailed/);
      assert.equal(signInButton()?.disabled, false);
    });
  });

  void it("shows a failed logout in a panel that opens again during it", async () => {
    await withPanel("codex", async ({ click, container, remount, answerLogout }) => {
      await click("localUsage.signOut");
      await remount();
      await answerLogout("error");
      assert.match(container.innerHTML, /localUsage\.signOutFailed(?!Tui)/);
      await click("localUsage.signOut");
      assert.doesNotMatch(container.innerHTML, /localUsage\.signOutFailed/, "a new sign-out clears the old note");
      await answerLogout("signed_out");
      assert.doesNotMatch(container.innerHTML, /localUsage\.signOutFailed/);
    });
  });

  void it("shows a late failed logout on the tab, and drops it when the user leaves the tab", async () => {
    await withPanel("claude", async ({ click, container, answerLogout }) => {
      await click("localUsage.signOut");
      await click("subscription.cli.codex");
      await click("subscription.cli.claude");
      await answerLogout("error");
      assert.match(container.innerHTML, /localUsage\.signOutFailed(?!Tui)/);
      await click("subscription.cli.codex");
      await click("subscription.cli.claude");
      assert.doesNotMatch(container.innerHTML, /localUsage\.signOutFailed/);
    });
  });

  void it("keeps one CLI's sign-out while another CLI's logout ends", async () => {
    await withPanel("claude", async ({ click, container, readNow, holdReads, releaseReads, answerLogout }) => {
      await click("localUsage.signOut");
      await click("subscription.cli.codex");
      await click("localUsage.signOut");
      await readNow();
      // Claude's logout fails while Codex's logout still runs.
      holdReads();
      await answerLogout("error", "claude");
      await releaseReads();
      assert.match(container.innerHTML, /localUsage\.signedOut/);
      await answerLogout("signed_out", "codex");
      assert.match(container.innerHTML, /localUsage\.signedOut/);
      await click("subscription.cli.claude");
      assert.doesNotMatch(container.innerHTML, /localUsage\.signedOut/);
    });
  });
});

void describe("CLI update", () => {
  const withUpdate: CliUsageReport = {
    ...report,
    clis: report.clis.map((entry) =>
      entry.cli === "claude" ? { ...entry, update: { current: "2.1.0", latest: "2.1.5" } } : entry,
    ),
  };
  const onUpdate = () => Promise.resolve("updated" as const);

  void it("shows the download button only when a newer version exists", () => {
    assert.match(render({ report: withUpdate, onUpdate }), /aria-label="localUsage\.update"/);
    assert.doesNotMatch(render({ report, onUpdate }), /aria-label="localUsage\.update"/);
    assert.doesNotMatch(render({ report: withUpdate }), /aria-label="localUsage\.update"/, "not wired");
    assert.doesNotMatch(
      render({ report: withUpdate, onUpdate, defaultCli: "codex" }),
      /aria-label="localUsage\.update"/,
      "only the CLI with the update",
    );
  });

  void it("updates the shown CLI, and notes a failed update", async () => {
    const calls: string[] = [];
    let status: "updated" | "error" = "error";
    const update = (cli: string) => {
      calls.push(cli);
      return Promise.resolve(status);
    };
    await inDom(async ({ show, click, container }) => {
      await show({ report: withUpdate, onUpdate: update });
      await click("localUsage.update");
      assert.deepEqual(calls, ["claude"]);
      assert.match(container.innerHTML, /localUsage\.updateFailed/);
      status = "updated";
      await click("localUsage.update");
      assert.doesNotMatch(container.innerHTML, /localUsage\.updateFailed/);
    });
  });

  void it("fills a ring with the download while the update runs", async () => {
    let finish: (status: "updated") => void = () => {};
    let report: (progress: CliUpdateProgress) => void = () => {};
    const update = (_cli: string, onProgress: (progress: CliUpdateProgress) => void) => {
      report = onProgress;
      return new Promise<"updated">((resolve) => {
        finish = resolve;
      });
    };
    const { act } = await import("react");
    await inDom(async ({ show, click, container }) => {
      await show({ report: withUpdate, onUpdate: update });
      await click("localUsage.update");
      assert.match(container.innerHTML, /aria-label="localUsage\.updating"/, "size not known yet");
      assert.match(container.innerHTML, /animate-spin/);
      await act(async () => report({ status: "running", bytes: 120_000_000, total: 300_000_000 }));
      assert.match(container.innerHTML, /aria-label="localUsage\.updateProgress"/);
      assert.doesNotMatch(container.innerHTML, /animate-spin/, "a known size fills the ring instead");
      await act(async () => finish("updated"));
      assert.doesNotMatch(container.innerHTML, /localUsage\.updat(ing|eProgress)/);
    });
  });
});
