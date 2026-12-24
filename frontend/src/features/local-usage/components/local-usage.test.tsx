/*
 * node --test cannot load .tsx, so this runs through jiti (local-usage.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { JSDOM } from "jsdom";

import type { CliProvider } from "@/shared/lib/cli-providers";
import { FULL_TRANSLATION_LOCALES } from "@/shared/lib/locale";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { getActiveIntlLocale, setClientLocale } from "@/shared/lib/runtime-locale";
import type { CliUpdate, CliUpdateProgress } from "../lib/cli-update";
import { enumerateHourStarts, providerUsage, type TokenReport } from "../lib/token-usage";
import type { TokenUsageState } from "./LocalCliUsagePanel";
import {
  SIGN_IN_POLL_MS,
  afterSignOut,
  markSignedOut,
  signInFrom,
  signInPollActive,
  type CliUsageReport,
  type CliUsageTotals,
} from "../lib/cli-usage";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
// Radix picks its layout effect when it loads and skips it with no document, so a
// dialog or tooltip could never open in the DOM tests below. Show it a document for the import only.
// Each module that loads Radix must load here, not in the static imports above.
(globalThis as { document?: unknown }).document = new JSDOM("").window.document;
const { LocalCliUsagePanel, LocalCliUsageView } = await import("./LocalCliUsagePanel");
const { ACCOUNTS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { CliUpdateButton, CliUpdateNote } = await import("./CliUpdate");
const { clampSpan, spanBounds } = await import("@/shared/ui/range-picker");
const { loadUpdates, readUpdates, refreshUpdates, resetUpdatesForTests, runUpdate } = await import("../lib/update-store");
const { resetLogoutsForTests } = await import("../lib/logout-store");
const { resetSetupsForTests } = await import("../hooks/use-local-cli-usage");
const { useCliTokenUsage } = await import("../hooks/use-cli-token-usage");
const { AccountInfo } = await import("./AccountInfo");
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
      windows: { "5h": zero, "7d": zero },
      quota: { status: "unavailable", windows: [] },
    },
    {
      cli: "claude",
      last_used_at: "2026-11-06T11:00:00+00:00",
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

const bucket = (provider: string, model: string, day: string, cost: number, input: number) => ({
  day,
  provider,
  model,
  totals: {
    uncached_input_tokens: input,
    cached_input_tokens: 0,
    cache_creation_tokens: 0,
    output_tokens: 10,
    reasoning_tokens: 0,
  },
  cost_usd: cost,
  cache_savings_usd: 0,
  category_cost_usd: { input: cost, cache_read: 0, cache_write: 0, output: 0 },
  fast_cost_usd: 0,
  ultrafast_cost_usd: 0,
  speed_premium_usd: 0,
  cost_source: "modelPriced" as const,
  records: 1,
  unpriced_records: 0,
  unpriced_tokens: 0,
  sessions: ["s1"],
});

const tokenReport: TokenReport = {
  days: 7,
  time_zone: "UTC",
  resolution: "day",
  since_day: "2026-11-01",
  until_day: "2026-11-07",
  buckets: [
    bucket("claude", "claude-opus", "2026-11-03", 1.5, 1000),
    bucket("pi", "pi-model", "2026-11-04", 0.25, 200),
  ],
  sessions: { claude: 1, pi: 1 },
  sources: [],
  pricing: { status: "ok", fetched_at: null, known_models: 1 },
};

const tokens = (over: Partial<TokenUsageState> = {}): TokenUsageState => ({
  report: tokenReport,
  loading: false,
  failed: false,
  days: 7,
  customFrom: null,
  customTo: null,
  onDays: () => {},
  onCustom: () => {},
  ...over,
});

void describe("LocalCliUsageView with several accounts", () => {
  const withAccounts = (status: "ok" | "reconnect", accountName = ""): CliUsageReport => ({
    ...report,
    clis: report.clis.map((entry) =>
      entry.cli === "claude"
        ? {
            ...entry,
            account_name: accountName,
            accounts: [
              { id: "a", name: "Work", quota: { status, windows: status === "ok" ? [{ window: "5h", used_percent: 37, resets_at: null }] : [] } },
            ],
          }
        : entry,
    ),
  });

  /** The used percent of each bar, before and after the added account's title. */
  const bars = (html: string) =>
    html.split(">Work<").map((part) => [...part.matchAll(/aria-valuenow="([\d.]+)"/g)].map((match) => Math.round(Number(match[1]))));

  void it("shows the limits of each account under its own name", () => {
    const html = render({ report: withAccounts("ok"), tokens: tokens() });
    assert.deepEqual(bars(html), [[100, 22], [37]]);
    assert.match(html, /cli_accounts\.this_mac/);
    assert.match(html, /localUsage\.tokens\.allAccounts/);
    const named = render({ report: withAccounts("ok", "Home") });
    assert.match(named, />Home</);
    assert.doesNotMatch(named, /cli_accounts\.this_mac/);
  });

  void it("says that an added account is signed out and keeps the others", () => {
    const html = render({ report: withAccounts("reconnect") });
    assert.deepEqual(bars(html), [[100, 22], []]);
    assert.match(html.split(">Work<")[1] ?? "", /localUsage\.signedOut/);
  });

  void it("shows no account name with one account", () => {
    const html = render({ report, tokens: tokens() });
    assert.doesNotMatch(html, /cli_accounts\.this_mac|localUsage\.tokens\.allAccounts/);
  });
});

void describe("LocalCliUsageView", () => {
  void it("shows only a percent bar for each window, session first, with no heading, totals, note or button", () => {
    const html = render({ report });
    assert.equal(html.match(/role="progressbar"/g)?.length, 2);
    assert.ok(html.indexOf("localUsage.window.5h") < html.indexOf("localUsage.window.7d"));
    assert.match(html, /localUsage\.used/);
    assert.match(html, /localUsage\.resets/);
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

  void it("shows the cost and tokens of the picked CLI under its limits, with the period and refresh", () => {
    const html = render({ report, tokens: tokens() });
    const parts = new JSDOM(html).window.document.querySelectorAll("[data-usage-tokens]");
    assert.deepEqual(
      [...parts].map((each) => each.getAttribute("data-usage-tokens")),
      ["claude"],
    );
    assert.ok(html.lastIndexOf('role="progressbar"') < html.indexOf("data-usage-tokens"));
    // One timeline, with a cost and tokens switch that it names; the period table is gone.
    assert.equal(html.split("localUsage.chart.daily").length - 1, 3);
    assert.match(html, /role="radiogroup" aria-label="localUsage\.chart\.daily"/);
    assert.doesNotMatch(html, /localUsage\.(sessions|apiEstimate|tokenCount|breakdown\.days)/);
    assert.match(html, /claude-opus/);
    assert.match(html, /\$1\.50/);
    // Pi's records belong to its own switcher option, not to Claude Code.
    assert.doesNotMatch(html, /pi-model/);
    assert.match(html, /aria-label="usage\.range\.label"/);
    assert.doesNotMatch(html, /localUsage\.page\.refresh/);
    // Codex has limits but no record in the period.
    assert.match(render({ report, tokens: tokens(), defaultCli: "codex" }), /localUsage\.empty/);
  });

  void it("offers an update only when Skynet can run it, and says what else it knows", () => {
    const base: CliUpdate = {
      id: "fx",
      current: "1.0.0",
      latest: "1.1.0",
      status: "available",
      automatic: true,
      manual: null,
    };
    const ended = (status: CliUpdateProgress["status"], reason: string | null = null) => ({
      status,
      bytes: null,
      total: null,
      version: "1.0.0",
      reason,
    });
    const read = (update: CliUpdate, progress?: CliUpdateProgress) => {
      const html = renderToStaticMarkup(
        <TooltipProvider>
          <CliUpdateButton name="fx" update={update} progress={progress} onUpdate={() => {}} />
          <CliUpdateNote name="fx" update={update} progress={progress} />
        </TooltipProvider>,
      );
      const page = new JSDOM(html).window.document;
      return {
        button: page.querySelector("button")?.getAttribute("aria-label") ?? null,
        note: page.querySelector("[role=status] p")?.textContent ?? null,
        code: page.querySelector('code[dir="ltr"]')?.textContent ?? null,
        visibleNote: !page.querySelector("[role=status]")!.classList.contains("sr-only"),
      };
    };
    const show = (...args: Parameters<typeof read>) => {
      const { visibleNote, ...rest } = read(...args);
      assert.equal(visibleNote, rest.note !== null, "a note that has text shows");
      return rest;
    };
    const button = "localUsage.update";
    assert.deepEqual(show(base), { button, note: null, code: null });
    assert.deepEqual(show({ ...base, status: "current" }), { button: null, note: null, code: null });
    assert.deepEqual(show({ ...base, latest: null, status: "unknown" }), {
      button: null,
      note: "localUsage.updateUnknown",
      code: null,
    });
    const manual = { ...base, automatic: false, manual: "pnpm add -g fx" };
    assert.deepEqual(show(manual), {
      button: null,
      note: "localUsage.updateManual",
      code: "pnpm add -g fx",
    });
    assert.deepEqual(show({ ...manual, manual: null }), {
      button: null,
      note: "localUsage.updateOther",
      code: null,
    });
    assert.deepEqual(show(base, ended("running")), {
      button: "localUsage.updating",
      note: null,
      code: null,
    });
    // A success shows only the check mark; the text is for screen readers.
    assert.deepEqual(read({ ...base, status: "current" }, ended("updated")), {
      button: "localUsage.updated",
      note: "localUsage.updated",
      code: null,
      visibleNote: false,
    });
    // After a failure the button stays, for one more try.
    for (const [status, note] of [
      ["busy", "localUsage.updateBusy"],
      ["unchanged", "localUsage.updateUnchanged"],
      ["timeout", "localUsage.updateTimeout"],
      ["error", "localUsage.updateFailed"],
    ] as const) {
      assert.deepEqual(show(base, ended(status)), { button, note, code: null });
    }
    assert.equal(show(base, ended("error", "no space")).code, "no space");
  });

  // The share titles sit beside "Totals" under the level-2 tab title, so all are level 3.
  void it("titles the share bars and totals as level-3 headings", () => {
    const html = render({ report, tokens: tokens() });
    const headings = [
      ...new JSDOM(html).window.document.querySelectorAll('[data-usage-tokens] [role="heading"]'),
    ];
    const level = (key: string) =>
      headings.find((each) => each.textContent === key)?.getAttribute("aria-level");
    assert.equal(level("localUsage.share.costByType"), "3");
    assert.equal(level("localUsage.totals"), "3");
    assert.doesNotMatch(html, /<h[4-6]/);
  });

  void it("shows no cost and token part without the token report", () => {
    assert.doesNotMatch(render({ report }), /data-usage-tokens/);
  });

  void it("renders no empty token box, which would add a gap, when no read runs or failed", () => {
    const html = render({ report, tokens: tokens({ report: null }) });
    assert.doesNotMatch(html, /data-usage-tokens/);
    const panel = new JSDOM(html).window.document.getElementById("local-cli-usage-panel");
    assert.ok(panel, "no usage box");
    const empty = [...panel.children].filter((child) => child.childNodes.length === 0);
    assert.equal(empty.length, 0, "an empty child adds a gap under the limits");
  });

  void it("says when the token report fails or the prices are offline", () => {
    assert.match(
      render({ report, tokens: tokens({ report: null, failed: true }) }),
      /localUsage\.tokens\.loadFailed/,
    );
    assert.match(
      render({ report, tokens: tokens({ report: null, loading: true }) }),
      /localUsage\.tokens\.loading/,
    );
    const offline = {
      ...tokenReport,
      pricing: { status: "unavailable", fetched_at: null, known_models: 0 },
    };
    assert.match(
      render({ report, tokens: tokens({ report: offline }) }),
      /localUsage\.pricesOffline/,
    );
  });

  void it("asks the user to sign in when the backend could not refresh the sign-in", () => {
    const html = render({ report: withQuota("claude", { status: "reconnect", windows: [] }) });
    assert.match(html, /localUsage\.reconnect/);
    assert.doesNotMatch(html, /role="progressbar"/);
  });

  void it("shows the connect terminal in place of the usage for a signed-out CLI when connect is on", () => {
    for (const cli of ["claude", "codex"] as const) {
      const html = render({
        report: withQuota(cli, { status: "reconnect", windows: [] }),
        defaultCli: cli,
        connect: true,
      });
      assert.match(html, /aria-label="localUsage\.terminal\.label"/);
      // The switcher already picked the CLI, so the terminal offers only that one.
      assert.match(html, new RegExp(`data-cli="${cli}"`));
      assert.doesNotMatch(html, /id="cli-terminal-/);
      assert.doesNotMatch(html, /localUsage\.reconnect/);
      assert.doesNotMatch(html, /localUsage\.unavailable/);
    }
  });

  void it("shows sign-out in a signed-in tab and the connect terminal in a signed-out tab, for every CLI", () => {
    const wiring = { onSignOut: () => Promise.resolve("signed_out" as const), connect: true };
    for (const cli of ["claude", "codex", "antigravity"] as const) {
      const entry = (status: "ok" | "reconnect"): CliUsageReport => ({
        ...report,
        clis: [
          {
            cli,
            last_used_at: null,
            windows: { "5h": zero, "7d": zero },
            quota: { status, windows: [] },
          },
        ],
      });
      const signedIn = render({ report: entry("ok"), defaultCli: cli, ...wiring });
      assert.match(signedIn, /aria-label="localUsage\.signOut"/);
      assert.doesNotMatch(signedIn, /localUsage\.terminal\.label/);
      const signedOut = render({ report: entry("reconnect"), defaultCli: cli, ...wiring });
      assert.match(signedOut, /localUsage\.terminal\.label/);
      assert.doesNotMatch(signedOut, /aria-label="localUsage\.signOut"/);
      // Another connected CLI keeps the row, so sign-in has a button where sign-out was.
      const added = {
        id: "acp:kiro",
        name: "Kiro",
        usage_key: null,
        needs_access: false,
        quota: { status: "none" as const, windows: [] },
      };
      const withRow = render({
        report: { ...entry("reconnect"), providers: [added] },
        defaultCli: cli,
        ...wiring,
      });
      assert.match(withRow, /aria-label="local_providers\.wizard\.step\.sign_in"/);
      assert.doesNotMatch(signedIn, /local_providers\.wizard\.step\.sign_in/);
    }
  });

  void it("offers sign-in for an added provider until its limits read", () => {
    const kiro = (status: "none" | "ok"): CliUsageReport => ({
      ...report,
      providers: [
        { id: "acp:kiro", name: "Kiro", usage_key: null, needs_access: false, quota: { status, windows: [] } },
      ],
    });
    const signIn = /aria-label="local_providers\.wizard\.step\.sign_in"/;
    const props = { defaultCli: "acp:kiro" as CliProvider, connect: true };
    assert.match(render({ report: kiro("none"), ...props }), signIn);
    assert.doesNotMatch(render({ report: kiro("ok"), ...props }), signIn);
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
    assert.ok(
      html.indexOf("subscription.cli.codex") < html.indexOf("subscription.cli.antigravity"),
    );
    assert.match(html, /aria-label="subscription\.cli\.antigravity"/);
    const agy: CliUsageReport = {
      ...report,
      clis: [
        ...report.clis,
        {
          cli: "antigravity",
          last_used_at: null,
          windows: { "5h": zero, "7d": zero },
          quota: { status: "reconnect", windows: [] },
        },
      ],
    };
    const signedOut = render({ report: agy, defaultCli: "antigravity" });
    assert.match(signedOut, /localUsage\.reconnect/);
    // agy signs in through its ACP server, so it gets the same connect terminal as the other CLIs.
    const wired = render({ report: agy, defaultCli: "antigravity", connect: true });
    assert.match(wired, /data-cli="antigravity"/);
    assert.doesNotMatch(wired, /localUsage\.reconnect/);
    const ok = render({
      report: {
        ...agy,
        clis: agy.clis.map((entry) =>
          entry.cli === "antigravity"
            ? {
                ...entry,
                quota: {
                  status: "ok",
                  windows: [{ window: "5h", used_percent: 40, resets_at: null }],
                },
              }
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

  void it("has each catalog key once, so no later text replaces an earlier one", () => {
    const ui = new URL("../../../../../i18n/locales/ui/", import.meta.url);
    for (const locale of FULL_TRANSLATION_LOCALES) {
      const keys = [...readFileSync(new URL(`${locale}.json`, ui), "utf8").matchAll(/^ {2}"([^"]+)":/gm)].map(
        (match) => match[1],
      );
      assert.ok(keys.length > 1_000, locale);
      assert.deepEqual(keys.filter((key, i) => keys.indexOf(key) !== i), [], locale);
    }
  });

  void it("ends no empty-state title with a full stop, in any language", () => {
    const ui = new URL("../../../../../i18n/locales/ui/", import.meta.url);
    for (const locale of FULL_TRANSLATION_LOCALES) {
      const texts = JSON.parse(
        readFileSync(new URL(`${locale}.json`, ui), "utf8"),
      ) as Record<string, string>;
      for (const key of ["localUsage.empty", "localUsage.noData", "localUsage.noWindowsTitle"])
        assert.match(texts[key] ?? "", /[^.。।]$/, `${locale} ${key}`);
    }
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
    // Every CLI has the icon: signed out, not read yet, added by the user, or known only from its logs.
    const kiro = { id: "acp:kiro", name: "Kiro", usage_key: null, needs_access: false, quota: { status: "none" as const, windows: [] } };
    const cases: Array<Parameters<typeof render>[0]> = [
      { report: null },
      { report: withQuota("claude", { status: "reconnect", windows: [] }) },
      { report, defaultCli: "antigravity" as const },
      { report: { ...report, providers: [kiro] }, defaultCli: "acp:kiro" as CliProvider },
      { report, tokens: tokens(), defaultCli: "pi" as CliProvider },
    ];
    for (const props of cases) assert.match(render(props), /aria-label="localUsage\.accountInfo"/);
  });

  void it("shows the same model section for both CLIs, and credits only for Codex", () => {
    const credits = { balance: null, resets_available: null, resets_expire_at: null };
    const claude = render({
      report: withQuota("claude", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 100, resets_at: "2026-11-12T15:00:00+00:00" }],
        models: [{ name: "Opus", used_percent: 12, resets_at: null }],
        credits: { ...credits, balance: 3 },
      }),
    });
    assert.doesNotMatch(claude, /localUsage\.limitHit/);
    assert.match(claude, /Opus/);
    assert.doesNotMatch(claude, /localUsage\.(extras|creditsLeft|reset\.)/);
    const codex = render({
      defaultCli: "codex",
      report: withQuota("codex", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 40, resets_at: null }],
        credits: { balance: 12.5, resets_available: 2, resets_expire_at: "2026-12-01T00:00:00+00:00" },
      }),
    });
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

  void it("never offers a reset for Claude, even with a full limit", () => {
    const html = render({
      report: withQuota("claude", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 100, resets_at: null }],
        credits: { balance: null, resets_available: 2, resets_expire_at: null },
      }),
      onCodexReset: async () => "reset" as const,
    });
    assert.doesNotMatch(html, /localUsage\.reset\./);
    assert.doesNotMatch(html, /localUsage\.extras/);
  });

  void it("says when the CLI's answer has a format it cannot read", () => {
    const html = render({ report: withQuota("claude", { status: "unknown", windows: [] }) });
    assert.match(html, /localUsage\.unknown/);
    assert.doesNotMatch(html, /localUsage\.unavailable/);
    // An unreadable answer does not say whether the CLI is signed in.
    assert.doesNotMatch(html, /localUsage\.reconnect/);
  });

  void it("holds the place of every token block while the first read runs", () => {
    const blocks = (state: TokenUsageState, root: string) => {
      const page = new JSDOM(render({ report, tokens: state })).window.document;
      return page.querySelector(root)!;
    };
    const loaded = blocks(tokens(), '[data-usage-tokens] [aria-busy="false"]');
    const bones = blocks(
      tokens({ report: null, loading: true }),
      '[role="status"].\\@container > [aria-hidden]',
    );
    assert.equal(bones.childElementCount, loaded.childElementCount);
    for (const columns of ["@md:grid-cols-2", "@2xl:grid-cols-4"])
      for (const view of [loaded, bones])
        assert.ok(view.innerHTML.includes(columns), `${columns} is in both views`);
  });

  void it("shows loading before the first report", () => {
    const html = render({ loading: true });
    assert.match(html, /localUsage\.loading/);
    assert.match(html, /react-loading-skeleton/);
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

  void it("polls with no report yet, and not for another CLI's sign-in", () => {
    assert.equal(signInPollActive(null, signIn, 1_000), true);
    // Claude reports signed out, but the sign-in is Codex's, and Codex reports ok.
    const codexOk = { ...signedOut.clis[0]!, cli: "codex" as const, quota: { status: "ok" as const, windows: [] } };
    const mixed: CliUsageReport = {
      ...signedOut,
      clis: [...signedOut.clis.filter((entry) => entry.cli !== "codex"), codexOk],
    };
    assert.equal(signInPollActive(mixed, signInFrom("codex", { seconds_left: 600 }, 1_000), 1_000), false);
  });
});

type ViewProps = Partial<React.ComponentProps<typeof LocalCliUsageView>>;
/** Mount the view in a jsdom page, run the steps, then restore the DOM-free globals. */
const nativeFetch = globalThis.fetch;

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
  // A connect terminal reads the login folders on mount. A test without its own fake backend
  // gets one that says each CLI is signed out.
  const realFetch = globalThis.fetch;
  const ownFake = realFetch !== nativeFetch;
  if (!ownFake) {
    globalThis.fetch = () => Promise.resolve(new Response(JSON.stringify({ status: "signed_out" }), { status: 200 }));
  }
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
          // A connect tab's name also says the CLI's state, as in "Codex: signed in".
          (item) =>
            item.textContent === text ||
            item.getAttribute("aria-label") === text ||
            item.getAttribute("aria-label")?.startsWith(`${text}: `),
        );
        assert.ok(target, `no ${text} button`);
        await act(async () => {
          (target as HTMLElement).click();
        });
      },
    });
  } finally {
    act(() => root.unmount());
    globalThis.fetch = realFetch;
    resetSetupsForTests();
    // Later tests must run without a DOM, as they did before this one.
    for (const [name, descriptor] of Object.entries(saved)) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete (globalThis as Record<string, unknown>)[name];
    }
  }
};

void describe("useCliTokenUsage", () => {
  void it("drops a report of another period when the new period fails", async () => {
    const realFetch = globalThis.fetch;
    let status = 200;
    globalThis.fetch = () => Promise.resolve(new Response(JSON.stringify(tokenReport), { status }));
    try {
      await inDom(async ({ mount, click, container }) => {
        window.__APP_ENV__ = { apiUrl: "https://api.test", appVersion: "0", localMode: true };
        const Probe = () => {
          const { report: held, failed, setDays } = useCliTokenUsage();
          return (
            <>
              <p>{`${held?.days ?? "none"} ${failed ? "failed" : "ok"}`}</p>
              <button onClick={() => setDays(30)}>30</button>
            </>
          );
        };
        const text = () => container.querySelector("p")?.textContent;
        await mount(<Probe />);
        assert.equal(text(), "7 ok");
        status = 400;
        await click("30");
        assert.equal(text(), "none failed");
      });
    } finally {
      globalThis.fetch = realFetch;
    }
  });
});

void describe("useCliTokenUsage after a custom range", () => {
  void it("drops a custom 7-day report when the 7-day period then fails", async () => {
    const realFetch = globalThis.fetch;
    let status = 200;
    globalThis.fetch = () => Promise.resolve(new Response(JSON.stringify(tokenReport), { status }));
    try {
      await inDom(async ({ mount, click, container }) => {
        window.__APP_ENV__ = { apiUrl: "https://api.test", appVersion: "0", localMode: true };
        const Probe = () => {
          const { report: held, failed, setDays, setCustom } = useCliTokenUsage();
          return (
            <>
              <p>{`${held?.days ?? "none"} ${failed ? "failed" : "ok"}`}</p>
              <button onClick={() => setDays(30)}>30</button>
              <button onClick={() => setCustom("2026-11-01", "2026-11-07")}>1-7</button>
              <button onClick={() => setDays(7)}>7</button>
            </>
          );
        };
        const text = () => container.querySelector("p")?.textContent;
        await mount(<Probe />);
        await click("30");
        await click("1-7");
        assert.equal(text(), "7 ok");
        status = 400;
        await click("7");
        assert.equal(text(), "none failed");
      });
    } finally {
      globalThis.fetch = realFetch;
    }
  });

  void it("stops loading when the user clears one day while a read is in flight", async () => {
    const realFetch = globalThis.fetch;
    const answer = () => new Response(JSON.stringify(tokenReport), { status: 200 });
    let release: (() => void) | null = null;
    let hang = false;
    globalThis.fetch = () =>
      hang
        ? new Promise<Response>((resolve) => {
            release = () => resolve(answer());
          })
        : Promise.resolve(answer());
    try {
      await inDom(async ({ mount, click, container }) => {
        window.__APP_ENV__ = { apiUrl: "https://api.test", appVersion: "0", localMode: true };
        const Probe = () => {
          const { loading, setDays, setCustom } = useCliTokenUsage();
          return (
            <>
              <p>{loading ? "loading" : "idle"}</p>
              <button onClick={() => setDays(30)}>30</button>
              <button onClick={() => setCustom(null, "2026-11-07")}>-7</button>
              <button onClick={() => release?.()}>+</button>
            </>
          );
        };
        const text = () => container.querySelector("p")?.textContent;
        await mount(<Probe />);
        assert.equal(text(), "idle");
        hang = true;
        await click("30");
        assert.equal(text(), "loading");
        await click("-7");
        await click("+");
        assert.equal(text(), "idle");
      });
    } finally {
      globalThis.fetch = realFetch;
    }
  });
});

void describe("providerUsage", () => {
  void it("gives the share of tokens with no price, not of records", () => {
    const priced = bucket("claude", "claude-opus", "2026-11-03", 1, 90);
    const free = { ...bucket("claude", "new-model", "2026-11-03", 0, 290), unpriced_records: 1, unpriced_tokens: 300 };
    const usage = providerUsage({ ...tokenReport, buckets: [priced, free] }, "claude");
    assert.equal(usage?.unpricedShare, 0.75);
  });
});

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
    await inDom(async ({ show, click, container }) => {
      await show({ onSignOut });
      await click("localUsage.signOut");
      assert.match(container.innerHTML, /localUsage\.signOutFailed/);
      await show({ report: signedOut, onSignOut });
      await show({ onSignOut });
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

  void it("names no sign-out command for agy, which has none", async () => {
    const agy: CliUsageReport["clis"][number] = {
      cli: "antigravity",
      last_used_at: null,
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
    let fresh = false;
    function Probe() {
      const { report: current, loading, fresh: answered } = useLocalCliUsage();
      fresh = answered;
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
      // The kept report can be from before a sign-in, so it must not start one.
      assert.equal(fresh, false);
      await act(async () => {
        answer(new Response(JSON.stringify(report), { status: 200 }));
      });
      assert.equal(fresh, true);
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
    /** Add a signed-in account to the panel's CLI, as the Providers settings do. */
    addAccount: (name: string) => Promise<void>;
    /** Keep the next usage reads open until `releaseReads`. */
    holdReads: () => void;
    releaseReads: () => Promise<void>;
    /** Answer the logout of `which` (default: the panel's CLI). */
    answerLogout: (status: "signed_out" | "error", which?: CliProvider) => Promise<void>;
    /** Close the panel and open it again on the same tab, as reopening Settings does. */
    remount: () => Promise<void>;
  };

  /** Mount the panel on `cli`'s tab against a fake backend whose logout answers only when the test says so. */
  const withPanel = async (
    cli: CliProvider,
    steps: (page: Page) => Promise<void>,
    onUpdate: (method: string, path: string) => unknown = () => ({ updates: [] }),
  ) => {
    const realFetch = globalThis.fetch;
    // Every CLI starts signed in, so each one shows a sign-out button.
    let usage: CliUsageReport = {
      ...report,
      clis: (["claude", "codex", "antigravity"] as const).map((item) => ({
        last_used_at: null,
        windows: { "5h": zero, "7d": zero },
        cli: item,
        quota: { status: "ok", windows: [] },
      })),
    };
    const answers = new Map<string, (value: Response) => void>();
    let held: Array<() => void> | null = null;
    globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      if (/\/updates?$/.test(String(input))) {
        const answer = onUpdate(init?.method ?? "GET", new URL(String(input)).pathname);
        return Promise.resolve(new Response(JSON.stringify(answer), { status: 200 }));
      }
      const logout = /\/([a-z]+)\/logout$/.exec(String(input));
      if (logout) {
        return new Promise<Response>((resolve) => {
          answers.set(logout[1]!, resolve);
        });
      }
      if (String(input).endsWith("/login-folder")) {
        const signedIn =
          usage.clis.find((item) => String(input).includes(`/${item.cli}/`))?.quota.status === "ok";
        return Promise.resolve(
          new Response(JSON.stringify({ status: signedIn ? "signed_in" : "signed_out" }), {
            status: 200,
          }),
        );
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
          addAccount: (name) =>
            act(async () => {
              const accounts = [{ id: name, name, quota: { status: "ok" as const, windows: [] } }];
              usage = { ...usage, clis: usage.clis.map((item) => (item.cli === cli ? { ...item, accounts } : item)) };
              window.dispatchEvent(new window.Event(ACCOUNTS_CHANGED_EVENT));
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
      resetUpdatesForTests();
      resetSetupsForTests();
    }
  };

  /** Open the info card with the keyboard and return its rows as label, value and direction. */
  const cardRows = async (container: HTMLElement) => {
    const { act } = await import("react");
    const icon = container.querySelector<HTMLElement>('[aria-label="localUsage.accountInfo"]')!;
    await act(async () => icon.focus());
    const card = document.querySelector('[role="tooltip"] dl')!;
    const rows = [...card.querySelectorAll("dt")].map((term) => {
      const value = term.nextElementSibling!;
      return [term.lastChild!.textContent, value.textContent, value.querySelector("bdi")?.getAttribute("dir") ?? null];
    });
    const logo = card.querySelector("dt:last-of-type > [aria-hidden=true]");
    await act(async () => icon.blur());
    return { rows, logo };
  };

  void it("gives every CLI the same three rows, with Unknown for what nobody reports", async () => {
    const entry = (id: string, current: string | null, status: CliUpdate["status"]): CliUpdate => ({
      id,
      current,
      latest: status === "unknown" ? null : current,
      status,
      automatic: id !== "pi",
      manual: null,
    });
    const realFetch = globalThis.fetch;
    let answer: () => Response = () =>
      new Response(
        JSON.stringify({
          updates: [
            entry("claude-code", "2.1.0", "current"),
            // An offline check still knows the installed version.
            entry("codex-cli", "0.180.0", "unknown"),
            entry("pi", "0.9.1", "current"),
            entry("acp:kiro", null, "unknown"),
          ],
        }),
      );
    globalThis.fetch = (input) =>
      Promise.resolve(
        String(input).endsWith("/updates") ? answer() : new Response("", { status: 404 }),
      );
    const unknown = "localUsage.valueUnknown";
    const rows = (email: string | null, plan: string | null, version: string | null) => [
      ["localUsage.account", email ?? unknown, email && "ltr"],
      ["localUsage.plan", plan ?? unknown, plan && "auto"],
      ["localUsage.cliVersion", version ?? unknown, version && "ltr"],
    ];
    try {
      await inDom(async ({ mount, container }) => {
        Object.assign(window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
        await loadUpdates();
        const read = async (tab: string, account: React.ComponentProps<typeof AccountInfo>["account"]) => {
          await mount(<AccountInfo key={tab} tab={tab} account={account} />);
          const card = await cardRows(container);
          assert.ok(card.logo, `${tab} has a logo`);
          return card.rows;
        };
        const full = { email: "dev@example.com", plan: "Max" };
        assert.deepEqual(await read("claude", full), rows("dev@example.com", "Max", "2.1.0"));
        assert.deepEqual(await read("claude", null), rows(null, null, "2.1.0"));
        assert.deepEqual(await read("codex", { ...full, plan: null }), rows("dev@example.com", null, "0.180.0"));
        assert.deepEqual(await read("pi", null), rows(null, null, "0.9.1"));
        assert.deepEqual(await read("acp:kiro", null), rows(null, null, null));
        assert.deepEqual(await read("grok", null), rows(null, null, null));
        // A check that gives no answer keeps the version.
        answer = () => new Response("", { status: 500 });
        await refreshUpdates();
        assert.deepEqual(await read("claude", null), rows(null, null, "2.1.0"));
      });
    } finally {
      globalThis.fetch = realFetch;
      resetUpdatesForTests();
    }
  });

  void it("shows a short word for an unknown value in every language, not the format error", async () => {
    try {
      await inDom(async ({ mount }) => {
        for (const locale of FULL_TRANSLATION_LOCALES) {
          const catalog = buildActiveCatalog(locale);
          window.__APP_MESSAGES__ = catalog;
          await mount(<AccountInfo key={locale} tab="grok" account={null} />);
          const { act } = await import("react");
          const icon = document.querySelector<HTMLElement>(`[aria-label="${catalog["localUsage.accountInfo"]}"]`)!;
          await act(async () => icon.focus());
          const values = [...document.querySelectorAll('[role="tooltip"] dd')].map((value) => value.textContent!);
          assert.equal(values.length, 3, locale);
          for (const value of values) {
            assert.ok(value.length > 0 && value.length < 25 && !/[{}.]/.test(value), `${locale}: ${value}`);
          }
          if (locale === "en") assert.deepEqual(values, ["Unknown", "Unknown", "Unknown"]);
          assert.match(catalog["localUsage.unknown"]!, /\{cli\}/, "the format error keeps its text");
        }
        window.__APP_MESSAGES__ = {};
        // The catalog is kept outside the window, so read the empty one before the next test.
        await mount(<AccountInfo tab="grok" account={null} />);
      });
    } finally {
      resetUpdatesForTests();
    }
  });

  /** An update from 1.0.0 to 1.1.0 of Codex, whose later checks answer with `after`. */
  const updateCodex = (after: () => unknown, steps: (page: Page, button: HTMLElement) => Promise<void>) => {
    const offered: CliUpdate = {
      id: "codex-cli",
      current: "1.0.0",
      latest: "1.1.0",
      status: "available",
      automatic: true,
      manual: null,
    };
    let posted = false;
    return withPanel(
      "codex",
      async (page) => {
        const { act } = await import("react");
        const button = page.container.querySelector<HTMLElement>('[aria-label="localUsage.update"]')!;
        button.focus();
        await page.click("localUsage.update");
        await act(async () => {});
        assert.equal(button.getAttribute("aria-label"), "localUsage.updated");
        await steps(page, button);
      },
      (method, path) => {
        if (path.endsWith("/updates")) return posted ? after() : { updates: [offered] };
        assert.equal(method, "POST");
        posted = true;
        return { status: "updated", bytes: null, total: null, version: "1.1.0", reason: null };
      },
    );
  };
  const noVersion = (): { updates: CliUpdate[] } => ({
    updates: [
      { id: "codex-cli", current: null, latest: null, status: "unknown", automatic: true, manual: null },
    ],
  });

  void it("keeps the version of the update when the check after it cannot read one", async () => {
    await updateCodex(noVersion, async ({ container }) => {
      assert.equal((await cardRows(container)).rows[2]![1], "1.1.0");
    });
  });

  void it("shows the updated version when a check during the update missed the CLI", async () => {
    const realFetch = globalThis.fetch;
    let release: (value: Response) => void = () => {};
    let checks = 0;
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
    globalThis.fetch = (input) => {
      if (!String(input).endsWith("/updates")) {
        return Promise.resolve(json({ status: "updated", bytes: null, total: null, version: "1.1.0", reason: null }));
      }
      checks += 1;
      // The first check is slow and answers after the update; the one after the update fails.
      if (checks > 1) return Promise.resolve(new Response("", { status: 500 }));
      return new Promise<Response>((resolve) => (release = resolve));
    };
    try {
      await inDom(async () => {
        Object.assign(window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
        const slow = loadUpdates();
        assert.equal(loadUpdates(), slow, "a second reader shares the running check");
        await runUpdate("codex-cli");
        assert.equal(checks, 2, "the end of an update starts its own check");
        release(json({ updates: [{ ...noVersion().updates[0], current: "1.0.0" }] }));
        await slow;
        assert.deepEqual(
          readUpdates().updates.map((item) => [item.id, item.current]),
          [["codex-cli", "1.1.0"]],
        );
      });
    } finally {
      globalThis.fetch = realFetch;
      resetUpdatesForTests();
    }
  });

  void it("moves the focus to the selected tab when the check mark goes", async () => {
    await updateCodex(noVersion, async ({ container }, button) => {
      const { act } = await import("react");
      assert.ok(document.activeElement === button);
      await act(() => new Promise((resolve) => setTimeout(resolve, 2_200)));
      assert.equal(button.isConnected, false);
      const tab = container.querySelector('[role="radio"][aria-checked="true"]');
      assert.ok(tab?.getAttribute("aria-label")?.startsWith("subscription.cli.codex"));
      assert.ok(document.activeElement === tab, "the selected tab has the focus");
    });
  });

  void it("keeps the focus on the button when an even newer version is available", async () => {
    const newer: CliUpdate = {
      id: "codex-cli",
      current: "1.1.0",
      latest: "1.2.0",
      status: "available",
      automatic: true,
      manual: null,
    };
    await updateCodex(
      () => ({ updates: [newer] }),
      async (_page, button) => {
        const { act } = await import("react");
        await act(() => new Promise((resolve) => setTimeout(resolve, 2_200)));
        assert.equal(button.isConnected, true);
        assert.equal(button.getAttribute("aria-label"), "localUsage.update");
        assert.ok(document.activeElement === button, "the button keeps the focus");
      },
    );
  });

  void it("leaves the focus where the user moved it during the check mark", async () => {
    await updateCodex(noVersion, async ({ container }, button) => {
      const { act } = await import("react");
      const other = container.querySelector<HTMLElement>('[aria-label="localUsage.signOut"]')!;
      await act(async () => other.focus());
      await act(() => new Promise((resolve) => setTimeout(resolve, 2_200)));
      assert.equal(button.isConnected, false);
      assert.ok(document.activeElement === other, "the focus stays");
    });
  });

  void it("updates a CLI on the click, keeps the progress over a remount and shows the result", async () => {
    const offered: CliUpdate = {
      id: "codex-cli",
      current: "1.0.0",
      latest: "1.1.0",
      status: "available",
      automatic: true,
      manual: null,
    };
    let update: CliUpdateProgress = { status: "running", bytes: 1, total: 4, version: null, reason: null };
    const calls: string[] = [];
    let changed = 0;
    await withPanel(
      "codex",
      async ({ click, container, remount }) => {
        const { act } = await import("react");
        window.addEventListener("skynet:host-cli-providers-changed", () => (changed += 1));
        assert.deepEqual(calls, ["GET /local/cli-usage/updates"], "an update starts only on a click");
        await click("localUsage.update");
        await act(async () => {});
        assert.ok(container.querySelector('[aria-label="localUsage.updateProgress"][aria-disabled]'));
        await remount();
        assert.ok(container.querySelector('[aria-label="localUsage.updateProgress"][aria-disabled]'));
        update = { ...update, status: "updated", version: "1.1.0" };
        const button = container.querySelector<HTMLElement>('[aria-label="localUsage.updateProgress"]')!;
        const size = [...button.classList].filter((name) => name.startsWith("size-"));
        button.focus();
        await act(() => new Promise((resolve) => setTimeout(resolve, 1_200)));
        const status = container.querySelector('[role="status"]')!;
        assert.equal(status.textContent, "localUsage.updated");
        assert.ok(status.classList.contains("sr-only"));
        // The ring became a check mark in the same button, which keeps its size and the focus.
        assert.equal(button.getAttribute("aria-label"), "localUsage.updated");
        assert.equal(button.getAttribute("aria-disabled"), "true");
        assert.deepEqual([...button.classList].filter((name) => name.startsWith("size-")), size);
        assert.match(button.className, /motion-reduce:animate-none/);
        assert.equal(document.activeElement, button);
        assert.equal(calls.filter((each) => each.startsWith("POST")).length, 1);
        assert.equal(changed, 1, "the model list reads again");
        // The check after the update failed to see the new version, but the card has it.
        assert.equal((await cardRows(container)).rows[2]![1], "1.1.0");
        await act(() => new Promise((resolve) => setTimeout(resolve, 2_000)));
        assert.equal(button.isConnected, false, "the check mark is gone");
        assert.equal(container.querySelector('[aria-label^="localUsage.update"]'), null);
        assert.ok(container.querySelector('[aria-label="localUsage.signOut"]'));
        assert.equal(container.querySelector('[role="status"]')?.textContent, "");
      },
      (method, path) => {
        calls.push(`${method} ${path}`);
        if (!path.endsWith("/updates")) return update;
        // The check after the update answers with nothing that the app can read.
        return update.status === "updated" ? null : { updates: [offered] };
      },
    );
  });

  void it("shows the check mark of each CLI once, on its own tab", async () => {
    const offer = (id: string): CliUpdate => ({
      id,
      current: "1.0.0",
      latest: "1.1.0",
      status: "available",
      automatic: true,
      manual: null,
    });
    const offers = [offer("claude-code"), offer("codex-cli")];
    const progress = { bytes: null, total: null, version: null, reason: null };
    const ended = new Set<string>();
    await withPanel(
      "codex",
      async ({ click, container, remount }) => {
        const { act } = await import("react");
        const wait = (ms: number) => act(() => new Promise((resolve) => setTimeout(resolve, ms)));
        const done = () => container.querySelector('[aria-label="localUsage.updated"]') !== null;
        const running = () => container.querySelector('[aria-label="localUsage.updating"]') !== null;
        await click("localUsage.update");
        await click("subscription.cli.claude");
        await click("localUsage.update");
        // Codex ends while the Claude Code tab shows, and Claude Code still runs.
        ended.add("codex-cli");
        await wait(1_200);
        assert.deepEqual([done(), running()], [false, true]);
        // The result waits for the visit, then goes when the user leaves in the middle of it.
        await wait(2_100);
        await click("subscription.cli.codex");
        assert.equal(done(), true);
        await click("subscription.cli.claude");
        assert.deepEqual([done(), running()], [false, true]);
        await click("subscription.cli.codex");
        assert.equal(done(), false);
        // Closing the panel during the check mark ends it too, with no timer left behind.
        await click("subscription.cli.claude");
        ended.add("claude-code");
        await wait(1_200);
        assert.equal(done(), true);
        await remount();
        await click("subscription.cli.claude");
        assert.deepEqual([done(), running()], [false, false]);
      },
      (method, path) => {
        if (path.endsWith("/updates"))
          return { updates: offers.map((each) => (ended.has(each.id) ? { ...each, current: "1.1.0", status: "current" } : each)) };
        const id = decodeURIComponent(path.split("/").at(-2)!);
        return ended.has(id)
          ? { ...progress, status: "updated", version: "1.1.0" }
          : { ...progress, status: "running" };
      },
    );
  });

  void it("shows a new account at once and keeps it when the first account signs out", async () => {
    await withPanel("claude", async ({ click, container, addAccount }) => {
      assert.doesNotMatch(container.innerHTML, />Work</);
      await addAccount("Work");
      assert.match(container.innerHTML, />Work</);
      await click("localUsage.signOut");
      assert.match(container.innerHTML, /localUsage\.signedOut/);
      assert.match(container.innerHTML, />Work</);
    });
  });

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
      const signInButton = () =>
        [...container.querySelectorAll("button")].find((item) => item.getAttribute("aria-label") === "localUsage.terminal.connect");
      assert.equal(signInButton()?.disabled, true, "no sign-in may start while the logout runs");
      await readNow();
      assert.match(container.innerHTML, /localUsage\.signedOut/);
      await answerLogout("signed_out");
      assert.match(
        container.innerHTML,
        /data-cli="codex"/,
        "the terminal offers the tab's CLI again",
      );
      assert.doesNotMatch(container.innerHTML, /localUsage\.signOutFailed/);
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
    await withPanel(
      "claude",
      async ({ click, container, readNow, holdReads, releaseReads, answerLogout }) => {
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
      },
    );
  });
});

void describe("LocalCliUsageView cost and tokens", () => {
  void it("adds a switcher option for a log-only CLI, with only its cost and tokens", async () => {
    await inDom(async ({ show, click, container }) => {
      await show({ tokens: tokens() });
      await click("Pi");
      const part = container.querySelector('[data-usage-tokens="pi"]');
      assert.ok(part, "no Pi part");
      assert.match(part.textContent ?? "", /pi-model/);
      assert.doesNotMatch(container.textContent ?? "", /claude-opus/);
      // A log-only CLI has no limits and no sign-in.
      assert.equal(container.querySelectorAll('[role="progressbar"]').length, 0);
      assert.equal(container.querySelector('[aria-label="localUsage.signOut"]'), null);
      await click("subscription.cli.claude");
      assert.ok(container.querySelector('[data-usage-tokens="claude"]'));
      assert.equal(container.querySelectorAll('[role="progressbar"]').length, 2);
    });
  });
});

void describe("LocalCliUsageView review fixes", () => {
  void it("falls back to the default CLI when the new period has no buckets of the picked one", async () => {
    await inDom(async ({ show, click, container }) => {
      await show({ tokens: tokens() });
      await click("Pi");
      assert.ok(container.querySelector('[data-usage-tokens="pi"]'));
      const noPi = { ...tokenReport, buckets: tokenReport.buckets.filter((each) => each.provider !== "pi") };
      await show({ tokens: tokens({ report: noPi }) });
      assert.ok(container.querySelector('[data-usage-tokens="claude"]'), "the screen shows nothing");
    });
  });

  void it("points the switcher's aria-controls at a box that renders for a log-only CLI", async () => {
    await inDom(async ({ show, click, container }) => {
      await show({ tokens: tokens() });
      await click("Pi");
      const pi = [...container.querySelectorAll("[aria-controls]")].find(
        (each) => each.getAttribute("aria-label") === "Pi",
      );
      const id = pi?.getAttribute("aria-controls");
      assert.ok(id, "the Pi segment controls no region");
      assert.ok(container.querySelector(`[id="${id}"]`)?.querySelector('[data-usage-tokens="pi"]'));
    });
  });

  void it("orders log-only CLIs the same way in every period", () => {
    const order = (providers: string[]) => {
      const buckets = providers.map((provider) => bucket(provider, `${provider}-model`, "2026-11-03", 1, 10));
      const html = render({ tokens: tokens({ report: { ...tokenReport, buckets } }) });
      const panel = 'aria-controls="local-cli-usage-panel"';
      return [...html.matchAll(/<button[^>]*>/g)]
        .map(([tag]) => tag)
        .filter((tag) => tag.includes(panel))
        .map((tag) => /aria-label="([^"]*)"/.exec(tag)?.[1] ?? "");
    };
    const first = order(["zeta", "grok", "muse", "pi", "opencode"]);
    assert.deepEqual(order(["opencode", "pi", "zeta", "muse", "grok"]), first);
    assert.deepEqual(first.slice(-5).map((label) => label.toLowerCase()), ["pi", "opencode", "muse", "grok", "zeta"]);
  });

  void it("makes the token blocks a size container, so the @sm, @md and @2xl columns can match", () => {
    const html = render({ tokens: tokens() });
    assert.match(html, /class="@container /);
    assert.match(html, /@md:grid-cols-2/);
  });

  void it("shows a 7-day period as today and the 6 days before it, as the backend counts it", () => {
    const html = render({ tokens: tokens() });
    const day = (back: number) => {
      const date = new Date();
      date.setDate(date.getDate() - back);
      return new Intl.DateTimeFormat(getActiveIntlLocale(), { day: "2-digit", month: "2-digit", year: "numeric" })
        .format(new Date(date.getFullYear(), date.getMonth(), date.getDate()));
    };
    assert.ok(html.includes(day(6)), "no first day 6 days back");
    assert.ok(!html.includes(day(7)), "the first day is 7 days back");
  });
});

void describe("enumerateHourStarts", () => {
  void it("gives exactly the 24 hour slots from since", () => {
    const hours = enumerateHourStarts("2026-03-09T12:00:30.000Z");
    assert.equal(hours.length, 24);
    assert.equal(hours[0], "2026-03-09T12:00:30.000Z");
    assert.equal(hours[23], "2026-03-10T11:00:30.000Z");
  });
});

void describe("range span limit", () => {
  void it("bounds both pickers to 366 days, both days included, and never past today", () => {
    assert.deepEqual(spanBounds("2025-01-01", "2025-06-01", "2026-12-19", 366), {
      fromMin: "2024-06-01",
      toMax: "2026-01-01",
    });
    assert.deepEqual(spanBounds("2026-06-01", null, "2026-12-19", 366), { fromMin: null, toMax: "2026-12-19" });
  });

  void it("moves the first day of a too long range up, and keeps a range that fits", () => {
    assert.deepEqual(clampSpan("2024-01-01", "2026-01-01", 366), ["2025-01-01", "2026-01-01"]);
    assert.deepEqual(clampSpan("2025-01-01", "2026-01-01", 366), ["2025-01-01", "2026-01-01"]);
    assert.deepEqual(clampSpan(null, "2026-01-01", 366), [null, "2026-01-01"]);
  });
});

// node --test cannot load .tsx, and the jiti runner spawns only this file, so the setup tests load from here.
await import("./cli-terminal.test");
