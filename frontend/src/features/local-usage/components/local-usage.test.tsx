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

import type { CliProvider } from "@/shared/lib/cli-providers";
import { layoutHint, rememberLayout, resetLayoutHintsForTests } from "@/shared/lib/layout-hint";
import { expectedWait } from "@/shared/lib/wait-estimate";
import { FULL_TRANSLATION_LOCALES } from "@/shared/lib/locale";
import { formatDuration, formatTimeLeft } from "@/shared/lib/formatters";
import { formatMsg } from "@/shared/lib/messages";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { getActiveIntlLocale, setClientLocale } from "@/shared/lib/runtime-locale";
import type { CliUpdate, CliUpdateProgress } from "../lib/cli-update";
import { enumerateHourStarts, providerUsage, type TokenReport } from "../lib/token-usage";
import type { TokenUsageState } from "./LocalCliUsagePanel";
import {
  type CliLogoutStatus,
  type CliUsageReport,
  type CliUsageTotals,
  type ProviderUsageEntry,
} from "../lib/cli-usage";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
// Radix picks its layout effect when it loads and skips it with no document, so a
// dialog or tooltip could never open in the DOM tests below. Show it a document for the import only.
// Each module that loads Radix must load here, not in the static imports above.
(globalThis as { document?: unknown }).document = new JSDOM("").window.document;
const { LocalCliUsagePanel, LocalCliUsageView } = await import("./LocalCliUsagePanel");
const { ACCOUNT_NAMES_CHANGED_EVENT, ACCOUNTS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { CliUpdateButton, CliUpdateNote, useCliUpdate } = await import("./CliUpdate");
const { CliUpdateControls } = await import("./CliUpdateControls");
const { HostNotice } = await import("./HostNotice");
const { clampSpan, spanBounds } = await import("@/shared/ui/range-picker");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { loadUpdates, readUpdates, refreshUpdates, resetUpdatesForTests, runUpdate } = await import("../lib/update-store");
const { resetLogoutsForTests } = await import("../lib/logout-store");
const { allowEngineUsage, redeemReset, resetSetupsForTests, useLocalCliUsage } = await import("../hooks/use-local-cli-usage");
const { SettingsModalProvider } = await import("@/features/settings");
const { useCliSignOut } = await import("../hooks/use-cli-sign-out");
const { useAccountTokenUsage, useCliTokenUsage } = await import("../hooks/use-cli-token-usage");
const { AccountInfo } = await import("./AccountInfo");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { TokenUsageBlocks } = await import("./TokenUsage");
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
  reportDays: 7,
  customFrom: null,
  customTo: null,
  onDays: () => {},
  onCustom: () => {},
  ...over,
});

type Quota = CliUsageReport["clis"][number]["quota"];
const used = (percent: number, account?: Quota["account"]): Quota => ({
  status: "ok",
  windows: [{ window: "5h", used_percent: percent, resets_at: null }],
  account,
});
const withAccounts = (own: Quota, work: Quota, order = ["first", "work"]): CliUsageReport => ({
  ...report,
  clis: report.clis.map((entry) =>
    entry.cli === "claude"
      ? { ...entry, quota: own, order, accounts: [{ id: "work", name: "Work", quota: work }] }
      : entry,
  ),
});
const bars = (page: ParentNode) =>
  [...page.querySelectorAll("[aria-valuenow]")].map((bar) => Number(bar.getAttribute("aria-valuenow")));

void describe("LocalCliUsageView with several accounts", () => {
  const barsOf = (props: Parameters<typeof render>[0]) => bars(new JSDOM(render(props)).window.document);

  void it("opens on the first account of the user's order and shows only that one", () => {
    assert.deepEqual(barsOf({ report: withAccounts(used(12), used(37)) }), [12]);
    assert.deepEqual(barsOf({ report: withAccounts(used(12), used(37), ["work", "first"]) }), [37]);
  });

  void it("offers no signed-out account, and the sign-in when each one is signed out", () => {
    const out: Quota = { status: "reconnect", windows: [] };
    assert.deepEqual(barsOf({ report: withAccounts(out, used(37)) }), [37]);
    assert.match(render({ report: withAccounts(out, out) }), /localUsage\.signedOut/);
    // The CLI list asks for a sign-in only when no account has one.
    const signIn = /local_providers\.wizard\.step\.sign_in/;
    assert.match(render({ report: withAccounts(out, out) }), signIn);
    for (const [own, work] of [[out, used(37)], [used(12), out], [used(12), used(37)]] as const)
      assert.doesNotMatch(render({ report: withAccounts(own, work) }), signIn);
  });

  void it("says unknown for an email and a plan that it does not know", () => {
    const rows = render({ report: withAccounts(used(12), used(37)) });
    assert.equal(rows.split(">localUsage.valueUnknown<").length - 1, 2);
    const known = render({ report: withAccounts(used(12, { email: "me@example.com", plan: "Max" }), used(37)) });
    assert.doesNotMatch(known, /localUsage\.valueUnknown/);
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
    // The only button is the CLI dropdown.
    assert.doesNotMatch(html, /<button(?![^>]*aria-label="localUsage\.cliToggle)/);
  });

  void it("opens on Claude Code, or on the given CLI", () => {
    const html = render({ report });
    assert.match(html, /aria-label="localUsage\.cliToggle, subscription\.cli\.claude"/);
    assert.match(html, /role="progressbar"/);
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
    // Pi's records do not belong to Claude Code.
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
    const panel = new JSDOM(html).window.document.querySelector('[aria-label^="localUsage.cliToggle"]')?.closest("body > div")
      ?.lastElementChild;
    assert.ok(panel, "no usage box");
    assert.ok(panel.querySelector('[role="progressbar"]'), "no usage in the box");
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

  void it("says that a CLI is signed out, and sends the user to its settings", async () => {
    for (const cli of ["claude", "codex", "antigravity", "droid"] as const) {
      const signedOut: CliUsageReport = {
        ...report,
        clis: [
          { cli, last_used_at: null, windows: { "5h": zero, "7d": zero }, quota: { status: "reconnect", windows: [] } },
        ],
      };
      const html = render({ report: signedOut, defaultCli: cli });
      assert.match(html, /localUsage\.signedOut/);
      assert.doesNotMatch(html, /role="progressbar"|localUsage\.(unavailable|openCliSettings)/);
      const opened: string[] = [];
      await inDom(async ({ show, click }) => {
        await show({ report: signedOut, defaultCli: cli, onOpenCli: (id) => opened.push(id) });
        await click("localUsage.openCliSettings");
      });
      assert.deepEqual(opened, [cli]);
    }
  });

  const withDroid = (quota: Quota, accounts: CliUsageReport["clis"][number]["accounts"] = []): CliUsageReport => ({
    ...report,
    clis: [
      ...report.clis,
      { cli: "droid", last_used_at: null, windows: { "5h": zero, "7d": zero }, quota, accounts },
    ],
  });

  void it("shows the plan windows of Factory Droid, then its named Droid Core windows, and no tokens", () => {
    const limit = (name: string, percent: number) => ({ name, used_percent: percent, resets_at: null });
    const html = render({
      report: withDroid({
        status: "ok",
        windows: [
          { window: "month", used_percent: 3, resets_at: null },
          { window: "5h", used_percent: 1, resets_at: null },
          { window: "7d", used_percent: 2, resets_at: null },
        ],
        models: [
          limit("Droid Core session", 4),
          limit("Droid Core weekly", 5),
          limit("Droid Core monthly", 6),
        ],
      }),
      defaultCli: "droid",
      tokens: tokens(),
    });
    const page = new JSDOM(html).window.document;
    assert.deepEqual(bars(page), [1, 2, 3, 4, 5, 6]);
    assert.deepEqual(
      [...page.querySelectorAll("[aria-valuenow]")].map((bar) => bar.getAttribute("aria-label")),
      [
        "localUsage.window.5h",
        "localUsage.window.7d",
        "localUsage.window.month",
        "localUsage.limit.session",
        "localUsage.limit.weekly",
        "localUsage.limit.monthly",
      ],
    );
    assert.match(html, /aria-label="localUsage\.cliToggle, Factory Droid"/);
    assert.equal(page.querySelector("[data-usage-tokens]"), null);
  });

  void it("asks the user to open Factory Droid once when its limits do not load", () => {
    const html = render({ report: withDroid({ status: "unavailable", windows: [] }), defaultCli: "droid" });
    assert.match(html, /localUsage\.openOnce/);
    assert.doesNotMatch(html, /localUsage\.(unavailable|signedOut)/);
  });

  void it("lists Factory Droid only when the report has it, and shows the use of each account", async () => {
    const two = withDroid(used(12), [{ id: "work", name: "Work", quota: used(37) }]);
    for (const [shown, listed] of [[report, false], [two, true]] as const) {
      await inDom(async ({ show }) => {
        await show({ report: shown });
        const names = (await openPicker()).map(optionText);
        assert.equal(names.some((text) => text.includes("Factory Droid")), listed);
      });
    }
    const barsOf = (props: Parameters<typeof render>[0]) => bars(new JSDOM(render(props)).window.document);
    assert.deepEqual(barsOf({ report: two, defaultCli: "droid" }), [12]);
    const second = { ...two, clis: two.clis.map((entry) => ({ ...entry, order: ["work", "first"] })) };
    assert.deepEqual(barsOf({ report: second, defaultCli: "droid" }), [37]);
  });

  void it("shows the limits of Antigravity", () => {
    const agy: CliUsageReport = {
      ...report,
      clis: [
        {
          cli: "antigravity",
          last_used_at: null,
          windows: { "5h": zero, "7d": zero },
          quota: { status: "ok", windows: [{ window: "5h", used_percent: 40, resets_at: null }] },
        },
      ],
    };
    const html = render({ report: agy, defaultCli: "antigravity" });
    assert.equal(html.match(/role="progressbar"/g)?.length, 1);
  });

  void it("says so when the CLI reports no window", () => {
    assert.match(render({ report: withQuota("claude", { status: "ok", windows: [] }) }), /localUsage\.noWindows/);
  });

  void it("has the signed-out line in the base and English catalogs", () => {
    const ui = new URL("../../../../../i18n/locales/ui/", import.meta.url);
    const text = (locale: string) =>
      (JSON.parse(readFileSync(new URL(`${locale}.json`, ui), "utf8")) as Record<string, string>)[
        "localUsage.signedOut"
      ] ?? "";
    assert.match(text("en"), /signed out/);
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
      for (const key of ["localUsage.empty", "localUsage.noWindowsTitle"])
        assert.match(texts[key] ?? "", /[^.。।]$/, `${locale} ${key}`);
    }
  });

  void it("shows the signed-in account and its plan, and not those of a signed-out CLI", () => {
    const account = { email: "dev@example.com", plan: "Claude Max" };
    const read = (status: "ok" | "reconnect") =>
      new JSDOM(render({ report: withQuota("claude", { status, windows: [], account }) })).window.document;
    const page = read("ok");
    const email = [...page.querySelectorAll("bdi")].find((each) => each.textContent === account.email);
    assert.equal(email?.getAttribute("dir"), "ltr");
    assert.match(page.body.textContent ?? "", /Claude Max/);
    assert.doesNotMatch(read("reconnect").body.textContent ?? "", /dev@example\.com|Claude Max/);
  });

  void it("translates the names of limits and shows no empty note above them", () => {
    const limit = { used_percent: 12, resets_at: null };
    const html = render({
      report: withQuota("claude", {
        status: "ok",
        windows: [],
        models: [
          { ...limit, name: "Monthly spend" },
          { ...limit, name: "Claude and GPT weekly" },
          { ...limit, name: "Opus" },
        ],
      }),
    });
    assert.match(html, /localUsage\.limit\.monthly_spend/);
    assert.match(html, /localUsage\.limit\.weekly/);
    assert.match(html, /Opus/);
    assert.doesNotMatch(html, /Monthly spend|localUsage\.noWindows/);
  });

  void it("shows the resets of Codex, and no section without one", () => {
    const claude = render({
      report: withQuota("claude", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 100, resets_at: "2026-11-12T15:00:00+00:00" }],
        models: [{ name: "Opus", used_percent: 12, resets_at: null }],
        credits: { resets_available: 0, resets_expire_at: null, options: [] },
      }),
    });
    assert.doesNotMatch(claude, /localUsage\.limitHit/);
    assert.match(claude, /Opus/);
    assert.doesNotMatch(claude, /localUsage\.(extras|reset\.)/);
    const codex = render({
      defaultCli: "codex",
      report: withQuota("codex", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 40, resets_at: null }],
        credits: { resets_available: 2, resets_expire_at: "2126-12-01T00:00:00+00:00" },
      }),
    });
    assert.match(codex, /localUsage\.extras/);
    assert.match(codex, /localUsage\.reset\.count/);
    assert.match(codex, /localUsage\.reset\.note/);
    assert.match(codex, /localUsage\.reset\.nextExpires/);
    // Without a reset action, for example in a test or a read-only view, no button shows.
    assert.doesNotMatch(codex, /localUsage\.reset\.use/);
  });

  void it("offers the Codex reset as an icon button named for screen readers", () => {
    const onReset = async () => ({ outcome: "reset" as const });
    const html = render({
      defaultCli: "codex",
      report: withQuota("codex", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 100, resets_at: null }],
        credits: { resets_available: 1, resets_expire_at: null },
      }),
      onReset,
    });
    assert.match(html, /data-size="icon-sm"[^>]*aria-label="localUsage\.reset\.use"|aria-label="localUsage\.reset\.use"[^>]*data-size="icon-sm"/);
    assert.match(html, /localUsage\.reset\.note/);
    const none = render({
      defaultCli: "codex",
      report: withQuota("codex", {
        status: "ok",
        windows: [],
        credits: { resets_available: 0, resets_expire_at: null },
      }),
      onReset,
    });
    assert.doesNotMatch(none, /localUsage\.reset\./);
  });

  void it("offers each kind of Claude reset by its name", () => {
    const html = render({
      report: withQuota("claude", {
        status: "ok",
        windows: [{ window: "7d", used_percent: 100, resets_at: null }],
        credits: {
          resets_available: 3,
          resets_expire_at: null,
          options: [
            { id: "weekly_a", kind: "weekly", count: 1, expires_at: "2126-12-01T00:00:00+00:00" },
            { id: "fable_a", kind: "fable", count: 2, expires_at: null },
          ],
        },
      }),
      onReset: async () => ({ outcome: "reset" as const }),
    });
    assert.match(html, /localUsage\.extras/);
    assert.match(html, /aria-label="localUsage\.reset\.use: localUsage\.reset\.weekly"/);
    assert.match(html, /aria-label="localUsage\.reset\.use: localUsage\.reset\.fable"/);
    assert.equal(html.match(/localUsage\.reset\.expires/g)?.length, 1);
    assert.doesNotMatch(html, /localUsage\.reset\.(note|nextExpires)/);
  });

  void it("says when the CLI's answer has a format it cannot read", () => {
    const html = render({ report: withQuota("claude", { status: "unknown", windows: [] }) });
    assert.match(html, /localUsage\.unknown/);
    assert.doesNotMatch(html, /localUsage\.unavailable/);
    // An unreadable answer does not say whether the CLI is signed in.
    assert.doesNotMatch(html, /localUsage\.signedOut/);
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

  void it("shows a bone for an account that a stored report does not know yet, until a read ends", () => {
    const stored = withQuota("claude", used(12));
    const unknown = />localUsage\.valueUnknown</;
    assert.doesNotMatch(render({ report: stored, fresh: false }), unknown);
    assert.match(render({ report: stored, fresh: true }), unknown);
    assert.match(render({ report: stored, fresh: false, failed: true }), unknown);
  });

  void it("keeps the period picker in place with no token report", () => {
    const picker = /aria-label="usage\.range\.label"/;
    assert.match(render({ report, tokens: tokens({ report: null, loading: true }) }), picker);
    // A custom range with one day set reads nothing yet.
    assert.match(
      render({
        report,
        tokens: tokens({ report: null, days: "custom", customFrom: "2026-01-01" }),
      }),
      picker,
    );
  });

  void it("takes the failure of the last token read away while the next one runs", () => {
    const failure = /localUsage\.tokens\.loadFailed/;
    assert.match(render({ report, tokens: tokens({ failed: true }) }), failure);
    assert.doesNotMatch(
      render({ report, tokens: tokens({ failed: true, loading: true }) }),
      failure,
    );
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

/** Run the steps on a clock that moves only when `pass` says so. */
const withClock = async (steps: (pass: (ms: number) => Promise<void>) => Promise<void>) => {
  let now = 0;
  mock.timers.enable({ apis: ["setInterval", "setTimeout"] });
  const clock = mock.method(performance, "now", () => now);
  const started = Date.now();
  const date = mock.method(Date, "now", () => started + now);
  try {
    await steps(async (ms) => {
      for (let passed = 0; passed < ms; passed += 100) {
        now += 100;
        await React.act(async () => mock.timers.tick(100));
      }
    });
  } finally {
    clock.mock.restore();
    date.mock.restore();
    mock.timers.reset();
  }
};

interface HeldRead {
  id: string;
  days: string | null;
  account: string | null;
  answer: (status?: number) => Promise<void>;
}

/** A backend whose token reads wait for `answer`, and which reports their progress. */
const withTokenReads = async (
  steps: (backend: {
    reads: HeldRead[];
    /** The read id of each progress request. */
    polls: string[];
    /** Replace the answer of the progress route. */
    onPoll: (reply: () => Promise<Response>) => void;
  }) => Promise<void>,
) => {
  // A wait time that an earlier test left would show as an estimate here.
  resetLayoutHintsForTests();
  const realFetch = globalThis.fetch;
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  const reads: HeldRead[] = [];
  const polls: string[] = [];
  let reply = () => Promise.resolve(json({ done: 1, total: 4, elapsed_ms: 3000 }));
  globalThis.fetch = (input) => {
    const url = new URL(String(input));
    const id = url.searchParams.get("read") ?? "";
    if (url.pathname.endsWith("/tokens/progress")) {
      polls.push(id);
      return reply();
    }
    if (!url.pathname.endsWith("/cli-usage/tokens")) return Promise.resolve(json({}, 404));
    const days = url.searchParams.get("days");
    return new Promise<Response>((resolve) => {
      reads.push({
        id,
        days,
        account: url.searchParams.get("account"),
        answer: (status = 200) =>
          React.act(async () => resolve(json({ ...tokenReport, days: Number(days) }, status))),
      });
    });
  };
  try {
    await steps({ reads, polls, onPoll: (next) => (reply = next) });
  } finally {
    globalThis.fetch = realFetch;
  }
};

const LOCAL_ENV = { apiUrl: "https://api.test", appVersion: "0", localMode: true } as const;

void describe("the progress of a token read", () => {
  const Usage = ({ usage }: { usage: CliUsageReport }) => {
    const { setDays, setCustom, ...state } = useCliTokenUsage();
    return (
      <>
        <LocalCliUsageView
          report={usage}
          loading={false}
          failed={false}
          tokens={{ ...state, onDays: setDays, onCustom: setCustom }}
        />
        <button onClick={() => setDays(30)}>30</button>
      </>
    );
  };

  void it("changes the period and the unit by the user's keys", async () => {
    await withTokenReads(({ reads }) =>
      inDom(async ({ mount, container }) => {
        window.__APP_ENV__ = LOCAL_ENV;
        await mount(<Usage usage={report} />);
        for (const each of reads.splice(0)) await each.answer();
        const press = (key: string) =>
          React.act(async () => {
            const init = { key, code: `Key${key.toUpperCase()}`, altKey: true, bubbles: true };
            document.body.dispatchEvent(new window.KeyboardEvent("keydown", init));
          });
        setKeyRules([
          { command: "usage.period.quarter", key: "alt+q" },
          { command: "usage.tokens", key: "alt+t" },
          { command: "usage.limits", key: "alt+l" },
        ]);
        try {
          const before = container.querySelector("[data-usage-tokens]")!.textContent;
          await press("t");
          assert.notEqual(container.querySelector("[data-usage-tokens]")!.textContent, before);
          await press("q");
          assert.deepEqual(reads.map(({ days }) => days), ["90"]);
          let scrolled: Element | null = null;
          window.HTMLElement.prototype.scrollIntoView = function (this: Element) {
            scrolled = this;
          };
          await press("l");
          assert.ok(scrolled);
          assert.equal(document.activeElement, scrolled);
          assert.ok(!(scrolled as Element).querySelector("[data-usage-tokens]"), "the limits, not the tokens");
        } finally {
          setKeyRules(null);
        }
        for (const each of reads.splice(0)) await each.answer();
      }),
    );
  });

  void it("keeps the bones of the stored period while a custom range shows", async () => {
    const Ranges = () => {
      const { setDays, setCustom, ...state } = useCliTokenUsage();
      return (
        <>
          <LocalCliUsageView
            report={report}
            loading={false}
            failed={false}
            tokens={{ ...state, onDays: setDays, onCustom: setCustom }}
          />
          <button onClick={() => setCustom("2026-11-01", "2026-11-07")}>1-7</button>
          <button onClick={() => setDays(30)}>30</button>
        </>
      );
    };
    await withTokenReads(({ reads }) =>
      inDom(async ({ mount, click }) => {
        window.__APP_ENV__ = LOCAL_ENV;
        const key = "usage:models:claude";
        const answerNext = async () => {
          for (const each of reads.splice(0)) await each.answer();
        };
        await mount(<Ranges />);
        await answerNext();
        assert.equal(layoutHint(key), 1);
        rememberLayout(key, 9);
        await click("1-7");
        await answerNext();
        assert.equal(layoutHint(key), 9);
        // The custom report is still on screen while the 30-day read runs.
        await click("30");
        assert.equal(layoutHint(key), 9);
        await answerNext();
        assert.equal(layoutHint(key), 1);
      }),
    );
  });

  for (const [name, usage, account] of [
    ["all accounts", report, null],
    ["one account", withAccounts(used(12), used(37)), "first"],
  ] as const) {
    void it(`shows over the first load and over the old numbers of a period change, for ${name}`, async () => {
      await withTokenReads(({ reads }) =>
        inDom(({ mount, click, container }) =>
          withClock(async (pass) => {
            window.__APP_ENV__ = LOCAL_ENV;
            const part = () => container.querySelector("[data-usage-tokens]")!;
            const bar = () =>
              part().querySelector('[role="progressbar"][aria-label="localUsage.tokens.loading"]');
            const read = (days: string) =>
              reads.find((each) => each.days === days && each.account === account)!;
            resetLayoutHintsForTests();
            await mount(<Usage usage={usage} />);
            await pass(6000);
            assert.equal(bar()?.getAttribute("aria-valuenow"), "25");
            assert.match(part().textContent ?? "", /shared\.wait\.time_left/);
            assert.ok(part().querySelector('[role="status"]'), "no skeleton under the progress");
            for (const each of reads) await each.answer();
            assert.ok(bar() === null, "the progress stays after the answer");
            assert.match(part().textContent ?? "", /claude-opus/);

            await click("30");
            await pass(6000);
            assert.equal(bar()?.getAttribute("aria-valuenow"), "25");
            const old = part().querySelector('[aria-busy="true"]');
            assert.ok(old?.classList.contains("opacity-50"));
            assert.match(old?.textContent ?? "", /claude-opus/);
            // The dimmed numbers must not dim the progress too.
            assert.ok(!old?.contains(bar()));
            await read("30").answer();
            assert.ok(part().querySelector('[aria-busy="true"]') === null);
          }),
        ),
      );
    });
  }

  void it("draws the bones of the empty states when the last visit had no limits and no models", async () => {
    await inDom(async ({ show, container }) => {
      const keys = ["usage:quota:claude", "usage:models:claude"];
      for (const key of keys) rememberLayout(key, 0);
      await show({ report: null, loading: true, tokens: tokens({ report: null, loading: true }) });
      const bones = [...container.querySelectorAll('[aria-hidden="true"].py-16')];
      assert.deepEqual(
        bones.map((each) => [...each.querySelectorAll("p")].map((line) => line.textContent)),
        [
          ["localUsage.noWindowsTitle", "localUsage.noWindows"],
          ["localUsage.empty", "localUsage.emptyBody"],
        ],
      );
      for (const each of bones) assert.ok(each.querySelector("p.max-w-xs"));
    });
  });

  const Probe = () => {
    const { report: held, loading, failed, wait, setDays } = useCliTokenUsage();
    const percent = wait?.fraction == null ? "-" : wait.fraction * 100;
    return (
      <>
        <p>{`${held?.days ?? "none"} ${loading ? "loading" : "idle"} ${failed ? "failed" : "ok"} ${percent}`}</p>
        <button onClick={() => setDays(30)}>30</button>
      </>
    );
  };

  void it("follows only the newest read, and ignores the late answers of a replaced one", async () => {
    await withTokenReads(({ reads, polls, onPoll }) =>
      inDom(({ mount, click, container }) =>
        withClock(async (pass) => {
          window.__APP_ENV__ = LOCAL_ENV;
          const text = () => container.querySelector("p")?.textContent;
          let answerPoll = (_body: unknown) => {};
          onPoll(
            () =>
              new Promise(
                (resolve) => (answerPoll = (body) => resolve(new Response(JSON.stringify(body)))),
              ),
          );
          await mount(<Probe />);
          await pass(500);
          assert.deepEqual(polls, [reads[0]!.id]);
          await pass(1000);
          assert.equal(polls.length, 1, "a second poll starts before the first one answers");
          const oldPoll = answerPoll;
          await click("30");
          await pass(6000);
          assert.notEqual(reads[1]!.id, reads[0]!.id);
          assert.deepEqual(polls.slice(1), [reads[1]!.id]);
          await React.act(async () => oldPoll({ done: 9, total: 10, elapsed_ms: 1 }));
          await reads[0]!.answer();
          assert.equal(text(), "none loading ok -");
          await React.act(async () => answerPoll({ done: 1, total: 2, elapsed_ms: 1500 }));
          assert.equal(text(), "none loading ok 50");
          await reads[1]!.answer();
          assert.equal(text(), "30 idle ok -");
        }),
      ),
    );
  });

  void it("goes on after a poll that fails, and stops when the read ends", async () => {
    await withTokenReads(({ reads, polls, onPoll }) =>
      inDom(({ mount, click, container }) =>
        withClock(async (pass) => {
          window.__APP_ENV__ = LOCAL_ENV;
          const text = () => container.querySelector("p")?.textContent;
          const bad = [
            () => Promise.reject(new Error("offline")),
            () => Promise.resolve(new Response("", { status: 500 })),
            () => Promise.resolve(new Response("null")),
          ];
          // Bad polls go on until the wait shows.
          const replies = [...bad, ...bad, ...bad, ...bad];
          onPoll(
            () =>
              replies.shift()?.() ??
              Promise.resolve(
                new Response(JSON.stringify({ done: 1, total: 2, elapsed_ms: 2000 })),
              ),
          );
          await mount(<Probe />);
          await pass(6000);
          assert.equal(polls.length, 12);
          assert.equal(text(), "none loading ok -");
          await pass(500);
          assert.equal(text(), "none loading ok 50");
          await reads[0]!.answer();
          const ended = polls.length;
          await pass(2000);
          assert.equal(polls.length, ended, "polls after the answer");

          await click("30");
          await pass(500);
          await reads[1]!.answer(500);
          const failed = polls.length;
          await pass(2000);
          assert.equal(polls.length, failed, "polls after the failure");
          assert.equal(text(), "none idle failed -");
        }),
      ),
    );
  });

  void it("learns only the read of the account it ends on, under a key with no account", async () => {
    const Tokens = ({ id }: { id: string }) => {
      useAccountTokenUsage({ cli: "claude", id }, tokens());
      return null;
    };
    await withTokenReads(({ reads }) =>
      inDom(({ mount }) =>
        withClock(async (pass) => {
          window.__APP_ENV__ = LOCAL_ENV;
          await mount(<Tokens id="first" />);
          await pass(8000);
          await mount(<Tokens id="work" />);
          await pass(2000);
          await reads.find((each) => each.account === "work")!.answer();
          assert.equal(expectedWait("usage:tokens:claude:7"), 2000);
        }),
      ),
    );
  });

  void it("stops when the view closes", async () => {
    await withTokenReads(({ polls }) =>
      inDom(({ mount }) =>
        withClock(async (pass) => {
          window.__APP_ENV__ = LOCAL_ENV;
          await mount(<Probe />);
          await pass(500);
          await mount(<span />);
          await pass(2000);
          assert.equal(polls.length, 1);
        }),
      ),
    );
  });

  void it("draws as many model bones as the CLI last showed models, and the empty state for none", async () => {
    resetLayoutHintsForTests();
    try {
      await inDom(async ({ show, container }) => {
        const rows = () =>
          container.querySelectorAll('[role="status"] [class^="h-[calc(2.25rem+1px)]"]').length;
        const first = tokens({ report: null, loading: true });
        await show({ tokens: first });
        assert.equal(rows(), 3);
        await show({ tokens: tokens() });
        await show({ tokens: first });
        assert.equal(rows(), 1);
        await show({ tokens: tokens({ report: { ...tokenReport, buckets: [] } }) });
        await show({ tokens: first });
        assert.equal(rows(), 0);
        assert.ok(
          container.querySelector('[data-usage-tokens] [role="status"].\\@container') === null,
        );
      });
    } finally {
      resetLayoutHintsForTests();
    }
  });

  void it("shows the time of a long read of the limits, outside the box that clips", async () => {
    await inDom(({ show, container }) =>
      withClock(async (pass) => {
        await show({ report: null, loading: true });
        await pass(6000);
        const bar = container.querySelector(
          '[role="progressbar"][aria-label="localUsage.loading"]',
        );
        assert.ok(bar);
        const clip = container.querySelector('[role="status"]')?.closest(".overflow-hidden");
        assert.ok(clip && !clip.contains(bar));
        await show({});
        assert.ok(container.querySelector('[aria-label="localUsage.loading"]') === null);
      }),
    );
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

void describe("the limits as used or left", () => {
  void it("fills the bar with the part that Settings names", async () => {
    const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
    await inDom(async ({ mount, container }) => {
      const bar = () => container.querySelector("[aria-valuenow]")!.getAttribute("aria-valuenow");
      await mount(<LocalCliUsageView report={withAccounts(used(12), used(37))} loading={false} failed={false} />);
      assert.equal(bar(), "12");
      assert.match(container.textContent!, /localUsage\.used/);
      await React.act(async () => setDevicePrefs({ usageLimitsAs: "left" }));
      assert.equal(bar(), "88");
      assert.match(container.textContent!, /localUsage\.left/);
      assert.doesNotMatch(container.textContent!, /localUsage\.used/);
      await React.act(async () => setDevicePrefs({ usageLimitsAs: "used" }));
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
void describe("the wait for a CLI's limits", () => {
  type Clis = CliUsageReport["clis"];
  const read = (claude: Quota, codex: Quota, work: Quota): CliUsageReport => ({
    ...report,
    clis: (["claude", "codex"] as const).map((cli) => ({
      cli,
      last_used_at: null,
      windows: {},
      quota: cli === "claude" ? claude : codex,
      accounts: cli === "claude" ? [{ id: "work", name: "Work", quota: work }] : [],
    })) as Clis,
  });
  const loading: Quota = { status: "loading", windows: [], refreshing: true };
  const Limits = ({ first }: { first: CliProvider }) => {
    const { report: held, loading: reading, failed } = useLocalCliUsage();
    return <LocalCliUsageView report={held} loading={reading} failed={failed} defaultCli={first} />;
  };

  void it("counts from the start of the read, not from when the CLI shows", async () => {
    resetLayoutHintsForTests();
    const realFetch = globalThis.fetch;
    let answer = read(used(1), used(1), used(1));
    globalThis.fetch = () => Promise.resolve(new Response(JSON.stringify(answer)));
    try {
      await inDom(({ mount }) =>
        withClock(async (pass) => {
          window.__APP_ENV__ = LOCAL_ENV;
          // An earlier test can leave a report; this one ends its reads.
          await mount(<Limits first="claude" />);
          await mount(<span />);
          answer = { ...answer, clis: [] };
          await mount(<Limits first="claude" />);
          await mount(<span />);
          answer = read(loading, loading, loading);
          await mount(<Limits first="claude" />);
          await pass(5000);
          answer = read({ status: "unavailable", windows: [] }, loading, loading);
          await pass(1000);
          assert.equal(expectedWait("usage:quota:claude"), null, "a failed read teaches nothing");
          await mount(<span />);
          await mount(<Limits first="codex" />);
          await pass(2000);
          answer = read(used(1), used(1), used(1));
          await pass(1000);
          const learned = expectedWait("usage:quota:codex") ?? 0;
          assert.ok(learned >= 8000 && learned <= 9000, `learned ${learned} ms`);
        }),
      );
    } finally {
      globalThis.fetch = realFetch;
      resetLayoutHintsForTests();
    }
  });
});

void describe("LocalCliUsagePanel accounts", () => {
  for (const event of [ACCOUNTS_CHANGED_EVENT, ACCOUNT_NAMES_CHANGED_EVENT])
    void it(`shows a new account or name at once after ${event}`, async () => {
      const realFetch = globalThis.fetch;
      let usage = report;
      globalThis.fetch = (input) =>
        Promise.resolve(
          String(input).endsWith("/local/cli-usage")
            ? new Response(JSON.stringify(usage), { status: 200 })
            : new Response("{}", { status: 404 }),
        );
      try {
        await inDom(async ({ mount, container }) => {
          Object.assign(window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
          await mount(
            <SettingsModalProvider>
              <LocalCliUsagePanel />
            </SettingsModalProvider>,
          );
          await React.act(async () => {});
          const text = () => container.querySelector('[aria-label^="localUsage.cliToggle"]')?.getAttribute("aria-label");
          assert.equal(text(), "localUsage.cliToggle, subscription.cli.claude");
          const accounts = [{ id: "work", name: "Work", quota: { status: "ok" as const, windows: [] } }];
          usage = {
            ...report,
            clis: report.clis.map((item) => (item.cli === "claude" ? { ...item, accounts } : item)),
          };
          await React.act(async () => void window.dispatchEvent(new window.Event(event)));
          assert.equal(text(), "localUsage.cliToggle, subscription.cli.claude, cli_accounts.number");
          assert.ok((await openPicker()).length > 0);
          assert.deepEqual((await pick("subscription.cli.claude")).map(optionText).slice(1), [
            "cli_accounts.number",
            "cli_accounts.number (Work)",
          ]);
        });
      } finally {
        globalThis.fetch = realFetch;
      }
    });
});

void describe("CLI version notes, Update all and the host notice", () => {
  void it("warns about an installed version that does not work well", () => {
    for (const [status, note] of [
      ["broken", "localUsage.versionBroken"],
      ["unsupported", "localUsage.versionUnsupported"],
      ["limited", "localUsage.versionLimited"],
    ] as const) {
      const update = {
        id: "codex-cli",
        current: "1.0.0",
        latest: "1.1.0",
        status: "available" as const,
        automatic: true,
        manual: null,
        compatibility: { status, recommended: "1.1.0" },
      };
      const html = renderToStaticMarkup(<CliUpdateNote name="Codex" update={update} progress={undefined} />);
      assert.match(html, new RegExp(note));
    }
  });

  /** Mount the panel's own parts against a fake backend; `sent` lists the changes that it got. */
  const withBackend = async (
    answers: Record<string, unknown>,
    node: React.ReactNode,
    steps: (page: { click: (text: string) => Promise<void>; container: HTMLElement; sent: string[] }) => Promise<void>,
  ) => {
    const realFetch = globalThis.fetch;
    const sent: string[] = [];
    globalThis.fetch = (input, init) => {
      const path = new URL(String(input)).pathname;
      const method = init?.method ?? "GET";
      if (method !== "GET") sent.push(`${method} ${path} ${typeof init?.body === "string" ? init.body : ""}`.trim());
      const answer = answers[`${method} ${path}`];
      return Promise.resolve(new Response(JSON.stringify(answer ?? {}), { status: answer ? 200 : 404 }));
    };
    resetUpdatesForTests();
    try {
      await inDom(async ({ mount, click, container }) => {
        Object.assign(window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
        await mount(node);
        await React.act(async () => {});
        await steps({ click, container, sent });
      });
    } finally {
      globalThis.fetch = realFetch;
      resetUpdatesForTests();
    }
  };
  const available = (id: string, automatic = true) => ({
    id,
    current: "1.0.0",
    latest: "1.1.0",
    status: "available",
    automatic,
    manual: null,
  });
  const updated = { status: "updated", bytes: null, total: null, version: "1.1.0", reason: null };

  void it("updates each CLI that Skynet can update, and no other", async () => {
    const answers = {
      "GET /local/cli-usage/updates": {
        updates: [available("codex-cli"), available("opencode"), available("pi", false)],
      },
      "POST /local/cli-usage/providers/codex-cli/update": updated,
      "POST /local/cli-usage/providers/opencode/update": { ...updated, status: "error" },
    };
    await withBackend(answers, <CliUpdateControls />, async ({ click, container, sent }) => {
      await click("localUsage.updateAll");
      await React.act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
      assert.deepEqual(sent, [
        "POST /local/cli-usage/providers/codex-cli/update",
        "POST /local/cli-usage/providers/opencode/update",
      ]);
      assert.match(container.textContent!, /localUsage\.updateFailed/);
    });
  });

  void it("shows no Update all for one CLI, and no setting that it cannot read", async () => {
    const answers = { "GET /local/cli-usage/updates": { updates: [available("codex-cli")] } };
    await withBackend(answers, <CliUpdateControls />, async ({ container }) => {
      assert.equal(container.textContent, "");
    });
  });

  void it("turns the automatic updates on, and back off when the change fails", async () => {
    const answers: Record<string, unknown> = {
      "GET /local/cli-auto-update": { enabled: false },
      "PUT /local/cli-auto-update": { enabled: true },
    };
    await withBackend(answers, <CliUpdateControls />, async ({ container, sent }) => {
      const toggle = () => container.querySelector<HTMLElement>("[role=switch]")!;
      assert.equal(toggle().getAttribute("aria-checked"), "false");
      await React.act(async () => toggle().click());
      assert.deepEqual(sent, ['PUT /local/cli-auto-update {"enabled":true}']);
      assert.equal(toggle().getAttribute("aria-checked"), "true");
      delete answers["PUT /local/cli-auto-update"];
      await React.act(async () => toggle().click());
      assert.equal(toggle().getAttribute("aria-checked"), "true");
      assert.match(container.textContent!, /localUsage\.autoUpdateFailed/);
    });
  });

  void it("shows each host warning until the user hides it", async () => {
    const answers = {
      "GET /local/host-warnings": {
        warnings: [
          { kind: "memory", since: 1, bytes: 9 * 1024 ** 3 },
          { kind: "disk", since: 2, bytes: 1024 ** 3 },
        ],
      },
    };
    await withBackend(answers, <HostNotice />, async ({ click, container }) => {
      assert.match(container.textContent!, /localUsage\.host\.memoryText/);
      await click("localUsage.host.hideClear");
      assert.doesNotMatch(container.textContent!, /localUsage\.host\.memoryText/);
      assert.match(container.textContent!, /localUsage\.host\.diskText/);
      assert.match(window.localStorage.getItem("skynet:hidden-host-warnings")!, /"kind":"memory","since":1,"until":null/);
    });
  });
});

/** The update and sign-out controls of one CLI, wired as the CLI settings wire them. */
function CliControls({ cli, onPick }: { cli: CliProvider; onPick: (cli: CliProvider) => void }) {
  const row = React.useRef<HTMLDivElement>(null);
  const update = useCliUpdate(cli, cli, row);
  const signOut = useCliSignOut(cli);
  React.useEffect(() => void loadUpdates(), []);
  return (
    <>
      <div ref={row}>
        <button role="combobox" aria-label="picker" />
      </div>
      {(["claude", "codex", "antigravity"] as const).map((each) => (
        <button key={each} aria-label={`subscription.cli.${each}`} onClick={() => onPick(each)} />
      ))}
      {update.button}
      <button
        aria-label="localUsage.signOut"
        disabled={signOut.pending}
        onClick={() => void signOut.signOut()}
      />
      {update.note}
      <p>{signOut.failure}</p>
    </>
  );
}

function CliControlsPage({ first }: { first: CliProvider }) {
  const [cli, setCli] = React.useState(first);
  return <CliControls key={cli} cli={cli} onPick={setCli} />;
}

void describe("The sign-out and update of a CLI", () => {
  type Page = {
    click: (text: string) => Promise<void>;
    container: HTMLElement;
    signOutButton: () => HTMLButtonElement;
    /** Keep the next login-folder reads open until `releaseReads`. */
    holdReads: () => void;
    releaseReads: () => Promise<void>;
    /** Answer the logout of `which` (default: the first CLI). */
    answerLogout: (status: CliLogoutStatus, which?: CliProvider) => Promise<void>;
    /** Close the controls and open them again on the first CLI, as reopening Settings does. */
    remount: () => Promise<void>;
  };

  /** Mount the controls of `cli` against a fake backend whose logout answers only when the test says so. */
  const withControls = async (
    cli: CliProvider,
    steps: (page: Page) => Promise<void>,
    onUpdate: (method: string, path: string) => unknown = () => ({ updates: [] }),
  ) => {
    const realFetch = globalThis.fetch;
    const answers = new Map<string, (value: Response) => void>();
    const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
    let held: Array<() => void> | null = null;
    globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      if (/\/updates?$/.test(String(input)))
        return Promise.resolve(json(onUpdate(init?.method ?? "GET", new URL(String(input)).pathname)));
      const logout = /\/([a-z]+)\/logout$/.exec(String(input));
      if (logout) return new Promise<Response>((resolve) => void answers.set(logout[1]!, resolve));
      const queue = held;
      if (queue === null) return Promise.resolve(json({ status: "signed_out" }));
      return new Promise<Response>((resolve) => void queue.push(() => resolve(json({ status: "signed_out" }))));
    };
    try {
      await inDom(async ({ mount, click, container }) => {
        Object.assign(window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
        const { act } = await import("react");
        const open = async () => {
          await mount(<CliControlsPage first={cli} />);
          await act(async () => {});
        };
        await open();
        await steps({
          click,
          container,
          signOutButton: () => container.querySelector('[aria-label="localUsage.signOut"]')!,
          holdReads: () => {
            held = [];
          },
          releaseReads: async () => {
            const queue = held ?? [];
            held = null;
            await act(async () => queue.forEach((release) => release()));
          },
          answerLogout: async (status, which = cli) => {
            const answer = answers.get(which);
            assert.ok(answer, `no ${which} logout runs`);
            answers.delete(which);
            await act(async () => answer(json({ status })));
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

  void it("shows a bone for the version until the first check ends, also when that fails", async () => {
    const realFetch = globalThis.fetch;
    let end = () => {};
    globalThis.fetch = () =>
      new Promise((resolve) => (end = () => resolve(new Response("", { status: 500 }))));
    try {
      await inDom(async ({ mount, container }) => {
        Object.assign(window, {
          __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true },
        });
        await mount(<AccountInfo tab="claude" account={null} />);
        const version = async () => (await cardRows(container)).rows[2]![1];
        assert.notEqual(await version(), "localUsage.valueUnknown");
        await React.act(async () => end());
        assert.equal(await version(), "localUsage.valueUnknown");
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
    return withControls(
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
    await updateCodex(noVersion, async () => {
      assert.deepEqual(readUpdates().updates.map((item) => item.current), ["1.1.0"]);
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

  void it("moves the focus to the CLI dropdown when the check mark goes", async () => {
    await updateCodex(noVersion, async ({ container }, button) => {
      const { act } = await import("react");
      assert.ok(document.activeElement === button);
      await act(() => new Promise((resolve) => setTimeout(resolve, 2_200)));
      assert.equal(button.isConnected, false);
      assert.ok(document.activeElement === container.querySelector('[role="combobox"]'), "the dropdown has the focus");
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

  for (const joined of [false, true]) {
    const name = joined
      ? "learns nothing from an update that ran before the page loaded"
      : "counts an update from its start, also after the panel opens again";
    void it(name, async () => {
      resetLayoutHintsForTests();
      const offered: CliUpdate = {
        id: "codex-cli",
        current: "1.0.0",
        latest: "1.1.0",
        status: "available",
        automatic: true,
        manual: null,
      };
      const running: CliUpdateProgress = {
        status: "running",
        bytes: null,
        total: null,
        version: null,
        reason: null,
      };
      let update = joined ? { ...running, bytes: 2, total: 4 } : running;
      await withControls(
        "codex",
        async ({ click, container, remount }) => {
          await withClock(async (pass) => {
            await click("localUsage.update");
            update = { ...running, bytes: 2, total: 4 };
            await pass(5000);
            await remount();
            await pass(6000);
            const bar = container.querySelector('[role="progressbar"]')!;
            assert.equal(bar.getAttribute("aria-valuenow"), "50");
            // Half of the bytes took 11 seconds, so the other half takes as long. With no start there is no rate.
            const time = joined
              ? formatDuration(6)
              : formatMsg("shared.wait.time_left", { time: formatTimeLeft(11, "en") });
            assert.ok(bar.textContent?.includes(time), bar.textContent ?? "");
            update = { ...running, status: "updated", version: "1.1.0" };
            await pass(1000);
            const learned = expectedWait("cli-update:codex-cli");
            if (joined) assert.equal(learned, null);
            else assert.ok(learned !== null && learned >= 11_000 && learned <= 12_000, `${learned} ms`);
          });
        },
        (_method, path) => (path.endsWith("/updates") ? { updates: [offered] } : update),
      );
      resetLayoutHintsForTests();
    });
  }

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
    await withControls(
      "codex",
      async ({ click, container, remount }) => {
        const { act } = await import("react");
        window.addEventListener("skynet:host-cli-providers-changed", () => (changed += 1));
        assert.deepEqual(calls, ["GET /local/cli-usage/updates"], "an update starts only on a click");
        await click("localUsage.update");
        await act(async () => {});
        assert.ok(container.querySelector('[aria-label="localUsage.updateProgress"][aria-disabled]'));
        assert.match(container.textContent ?? "", /25%/, "the percent shows with no hover");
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
        // The check after the update failed to see the new version, but the store has it.
        assert.deepEqual(readUpdates().updates.map((item) => item.current), ["1.1.0"]);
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

  void it("shows the check mark of each CLI once, while that CLI shows", async () => {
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
    await withControls(
      "codex",
      async ({ click, container, remount }) => {
        const { act } = await import("react");
        const wait = (ms: number) => act(() => new Promise((resolve) => setTimeout(resolve, ms)));
        const done = () => container.querySelector('[aria-label="localUsage.updated"]') !== null;
        const running = () => container.querySelector('[aria-label="localUsage.updating"]') !== null;
        await click("localUsage.update");
        await click("subscription.cli.claude");
        await click("localUsage.update");
        // Codex ends while Claude Code shows, and Claude Code still runs.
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
        // Closing the settings during the check mark ends it too, with no timer left behind.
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

  const failureNote = {
    claude: /localUsage\.signOutFailed(?!Tui)/,
    codex: /localUsage\.signOutFailed(?!Tui)/,
    antigravity: /localUsage\.signOutFailedTui/,
  };
  for (const cli of ["claude", "codex", "antigravity"] as const) {
    void it(`signs ${cli} out at once, and says what to do when the logout fails`, async () => {
      await withControls(cli, async ({ click, container, signOutButton, answerLogout }) => {
        await click("localUsage.signOut");
        assert.equal(document.querySelector('[role="dialog"]'), null);
        assert.equal(signOutButton().disabled, true);
        await answerLogout("error");
        // Claude and Codex name their logout command; Antigravity has none.
        assert.match(container.innerHTML, failureNote[cli]);
        assert.equal(signOutButton().disabled, false, "the user can try again");
      });
    });
  }

  void it("names the saved key that keeps Antigravity signed in", async () => {
    await withControls("antigravity", async ({ click, container, answerLogout }) => {
      await click("localUsage.signOut");
      await answerLogout("mac_signed_in");
      assert.match(container.innerHTML, /localUsage\.signOutKeyLeft/);
    });
  });

  void it("runs until the folder read after the logout, so the CLI never shows as signed in again", async () => {
    await withControls("claude", async ({ click, container, signOutButton, holdReads, releaseReads, answerLogout }) => {
      await click("localUsage.signOut");
      holdReads();
      await answerLogout("signed_out");
      assert.equal(signOutButton().disabled, true);
      await releaseReads();
      assert.equal(signOutButton().disabled, false);
      assert.doesNotMatch(container.innerHTML, /localUsage\.signOut(Failed|KeyLeft)/);
    });
  });

  void it("shows a logout that still runs, and its failure, in settings that open again", async () => {
    await withControls("codex", async ({ click, container, signOutButton, remount, answerLogout }) => {
      await click("localUsage.signOut");
      await remount();
      assert.equal(signOutButton().disabled, true);
      await answerLogout("error");
      assert.match(container.innerHTML, failureNote.codex);
      await click("localUsage.signOut");
      assert.doesNotMatch(container.innerHTML, failureNote.codex, "a new sign-out clears the old note");
      await answerLogout("signed_out");
      assert.doesNotMatch(container.innerHTML, failureNote.codex);
    });
  });

  void it("shows a late failed logout on its CLI, and drops it when the user leaves that CLI", async () => {
    await withControls("claude", async ({ click, container, answerLogout }) => {
      await click("localUsage.signOut");
      await click("subscription.cli.codex");
      await answerLogout("error");
      assert.doesNotMatch(container.innerHTML, failureNote.claude, "the note is not Codex's");
      await click("subscription.cli.claude");
      assert.match(container.innerHTML, failureNote.claude);
      await click("subscription.cli.codex");
      await click("subscription.cli.claude");
      assert.doesNotMatch(container.innerHTML, failureNote.claude);
    });
  });

  void it("keeps one CLI's sign-out while another CLI's logout ends", async () => {
    await withControls("claude", async ({ click, signOutButton, answerLogout }) => {
      await click("localUsage.signOut");
      await click("subscription.cli.codex");
      assert.equal(signOutButton().disabled, false, "Codex has its own sign-out");
      await click("localUsage.signOut");
      await answerLogout("error", "claude");
      assert.equal(signOutButton().disabled, true);
      await answerLogout("signed_out", "codex");
      assert.equal(signOutButton().disabled, false);
    });
  });
});

/** A token report that names `providers`, with one model each. */
const logsOf = (...providers: string[]): TokenReport => ({
  ...tokenReport,
  buckets: providers.map((provider) => bucket(provider, `${provider}-model`, "2026-11-03", 1, 10)),
});

const menuItems = () => [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')];

const pressEnter = (target: HTMLElement) =>
  React.act(async () => {
    target.focus();
    target.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
  });

/** Open the CLI dropdown with the keyboard and return its items. */
const openPicker = async () => {
  // jsdom has no layout, so it lacks the calls that the open list makes.
  Object.assign(window.HTMLElement.prototype, { scrollIntoView() {}, hasPointerCapture: () => false });
  await pressEnter(document.querySelector<HTMLElement>('[aria-label^="localUsage.cliToggle"]')!);
  return menuItems();
};

/** Pick an item of the open dropdown and return the items of its next step. */
const pick = async (name: string) => {
  // A signed-out CLI also shows its state after the name.
  const names = [name, `${name}local_providers.wizard.step.sign_in`, `${name} local_providers.wizard.step.sign_in`];
  const item = menuItems().find((each) => names.includes(optionText(each)));
  assert.ok(item, `no ${name} item`);
  await pressEnter(item);
  return menuItems();
};

/** The option's name and state, without the title of its logo. */
const optionText = (option: HTMLElement) => {
  const copy = option.cloneNode(true) as HTMLElement;
  for (const hidden of copy.querySelectorAll("svg, [aria-hidden=true]")) hidden.remove();
  return copy.textContent;
};

void describe("LocalCliUsageView CLI dropdown", () => {
  void it("shows only cost and tokens for a CLI that the user picks and that has only logs", async () => {
    await inDom(async ({ show, container }) => {
      await show({ tokens: tokens({ report: logsOf("claude", "opencode") }) });
      assert.equal(container.querySelectorAll('[role="progressbar"]').length, 2);
      await openPicker();
      await pick("OpenCode");
      const part = container.querySelector('[data-usage-tokens="opencode"]');
      assert.match(part?.textContent ?? "", /opencode-model/);
      assert.doesNotMatch(container.textContent ?? "", /claude-model/);
      assert.equal(container.querySelectorAll('[role="progressbar"]').length, 0);
    });
  });

  void it("falls back to the default CLI when the new period has no buckets of the picked one", async () => {
    await inDom(async ({ show, container }) => {
      await show({ tokens: tokens({ report: logsOf("claude", "opencode") }) });
      await openPicker();
      await pick("OpenCode");
      assert.ok(container.querySelector('[data-usage-tokens="opencode"]'));
      await show({ tokens: tokens({ report: logsOf("claude") }) });
      assert.ok(container.querySelector('[data-usage-tokens="claude"]'), "the screen shows nothing");
    });
  });

  void it("lists the CLIs with a plan first, then log-only CLIs in one order, and no Pi", async () => {
    const signedOut = withQuota("codex", { status: "reconnect", windows: [] });
    for (const logs of [
      ["zeta", "grok", "muse", "pi", "opencode"],
      ["opencode", "pi", "zeta", "muse", "grok"],
    ]) {
      await inDom(async ({ show }) => {
        await show({ report: signedOut, tokens: tokens({ report: logsOf(...logs) }) });
        assert.deepEqual((await openPicker()).map(optionText), [
          "subscription.cli.claude",
          "subscription.cli.codexlocal_providers.wizard.step.sign_in",
          "subscription.cli.antigravity",
          "OpenCode",
          "Muse",
          "Grok Build",
          "zeta",
        ]);
      });
    }
  });

  void it("shows the use and tokens of the picked account, and changes nothing else", async () => {
    const realFetch = globalThis.fetch;
    const reads: string[] = [];
    globalThis.fetch = (input, init) => {
      const url = new URL(String(input));
      const account = url.searchParams.get("account");
      reads.push(`${init?.method ?? "GET"} ${url.pathname} ${url.searchParams.get("cli")} ${account}`);
      const body = { ...tokenReport, buckets: [bucket("claude", `model-of-${account}`, "2026-11-03", 1, 10)] };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    };
    try {
      await inDom(async ({ show, container }) => {
        Object.assign(window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
        const props = { report: withAccounts(used(12, { email: "", plan: "Max" }), used(37)), tokens: tokens() };
        await show(props);
        await React.act(async () => {});
        assert.match(container.textContent ?? "", /model-of-first/);
        const keys = ["usage:quota:claude", "usage:models:claude"];
        assert.deepEqual(keys.map((key) => layoutHint(key)), [1, 1]);
        for (const key of keys) rememberLayout(key, 9);

        await openPicker();
        const accounts = await pick("subscription.cli.claude");
        assert.deepEqual(accounts.map(optionText).slice(1), ["cli_accounts.numberMax", "cli_accounts.number (Work)"]);
        await pick("cli_accounts.number (Work)");
        await React.act(async () => {});
        assert.deepEqual(bars(container), [37]);
        assert.match(container.textContent ?? "", /model-of-work/);
        assert.doesNotMatch(container.textContent ?? "", /model-of-first/);
        // The next visit opens on the first account, so the second one leaves its bones alone.
        assert.deepEqual(keys.map((key) => layoutHint(key)), [9, 9]);
        assert.ok(reads.every((read) => read.startsWith("GET ")), reads.join());
        assert.deepEqual(reads.filter((read) => read.includes("/local/")), [
          "GET /local/cli-usage/tokens claude first",
          "GET /local/cli-usage/tokens claude work",
        ]);
      });
    } finally {
      globalThis.fetch = realFetch;
    }
  });

  void it("shows the tokens of the picked account of an added provider, and its limits only for the first", async () => {
    const realFetch = globalThis.fetch;
    const reads: string[] = [];
    globalThis.fetch = (input) => {
      const url = new URL(String(input));
      const account = url.searchParams.get("account");
      reads.push(`${url.pathname} ${url.searchParams.get("cli")} ${account}`);
      const body = { ...tokenReport, buckets: [bucket("opencode", `model-of-${account}`, "2026-11-03", 1, 10)] };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    };
    const openCode: ProviderUsageEntry = {
      id: "opencode",
      name: "OpenCode",
      usage_key: "opencode",
      needs_access: false,
      accounts: [{ id: "first", name: "" }, { id: "work", name: "Work" }],
      quota: { status: "ok", windows: [{ window: "5h", used_percent: 41, resets_at: null }] },
    };
    try {
      await inDom(async ({ show, container }) => {
        Object.assign(window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
        await show({ report: { ...report, providers: [openCode] }, tokens: tokens({ report: logsOf("opencode") }) });
        await openPicker();
        await pick("OpenCode");
        await pick("cli_accounts.number");
        await React.act(async () => {});
        assert.deepEqual(bars(container), [41]);
        assert.match(container.textContent ?? "", /model-of-first/);

        await openPicker();
        await pick("OpenCode");
        await pick("cli_accounts.number (Work)");
        await React.act(async () => {});
        assert.deepEqual(bars(container), []);
        assert.match(container.textContent ?? "", /localUsage\.firstAccountOnly/);
        assert.match(container.textContent ?? "", /model-of-work/);
        assert.deepEqual(reads.filter((read) => read.includes("/local/") && read.includes("opencode")), [
          "/local/cli-usage/tokens opencode first",
          "/local/cli-usage/tokens opencode work",
        ]);
      });
    } finally {
      globalThis.fetch = realFetch;
    }
  });
});

void describe("LocalCliUsageView balance of an added provider", () => {
  const textOf = async (quota: ProviderUsageEntry["quota"], renews_sign_in = false) => {
    let text = "";
    const kilo = { id: "acp:kilo", name: "Kilo", usage_key: null, needs_access: false, renews_sign_in, quota };
    await inDom(async ({ show, container }) => {
      await show({ report: { ...report, providers: [kilo] }, tokens: tokens() });
      await openPicker();
      await pick("Kilo");
      text = container.textContent ?? "";
    });
    return text;
  };

  void it("shows dollars, and credits with the day the CLI learned them, with no empty state", async () => {
    const usd = await textOf({ status: "ok", windows: [], balance: { amount: 1234.5, unit: "usd", as_of: null } });
    assert.match(usd, /dashboard\.workspace\.balance\.title.*1,234\.50/);
    assert.doesNotMatch(usd, /noWindows/);
    const credits = await textOf({
      status: "ok",
      windows: [],
      balance: { amount: 12.345, unit: "credits", as_of: "2026-11-03T12:00:00+00:00" },
    });
    assert.match(credits, /localUsage\.creditsLeft.*2026.*12\.3/);
    assert.doesNotMatch(credits, /noWindows|\$/);
  });

  void it("says that a signed-out provider is signed out", async () => {
    assert.match(await textOf({ status: "reconnect", windows: [] }), /localUsage\.signedOut/);
  });

  void it("shows the numbers together with the reason why a part is missing", async () => {
    const balance = { amount: 12.5, unit: "usd", as_of: null } as const;
    const notes = {
      needs_access: /localUsage\.allowAccessNote.*12\.50/,
      reconnect: /localUsage\.signedOut.*12\.50/,
      unavailable: /localUsage\.unavailable.*12\.50/,
    };
    for (const partial of ["needs_access", "reconnect", "unavailable"] as const) {
      const text = await textOf({ status: "ok", windows: [], balance, partial });
      assert.match(text, notes[partial]);
      assert.doesNotMatch(text, /noWindows|noData/);
    }
  });

  void it("asks the user to open the CLI once only when the CLI renews its sign-in then", async () => {
    const failed = { status: "unavailable", windows: [] } as const;
    assert.match(await textOf({ ...failed, windows: [] }, true), /localUsage\.openOnce/);
    assert.match(await textOf({ ...failed, windows: [] }), /localUsage\.unavailable/);
  });

  void it("sends one reset for two fast clicks, and only after the confirmation", async () => {
    const sent: unknown[][] = [];
    let answer: (result: { outcome: "reset" }) => void = () => {};
    await inDom(async ({ show, container }) => {
      await show({
        defaultCli: "codex",
        report: withQuota("codex", {
          status: "ok",
          windows: [],
          credits: { resets_available: 1, resets_expire_at: null, engine: true },
        }),
        onReset: (...args) => {
          sent.push(args);
          return new Promise((resolve) => (answer = resolve));
        },
      });
      await React.act(async () => container.querySelector<HTMLElement>('[aria-label="localUsage.reset.use"]')!.click());
      assert.deepEqual(sent, []);
      const confirm = [...document.querySelectorAll("button")].find((item) => item.textContent === "localUsage.reset.use");
      assert.ok(confirm);
      await React.act(async () => {
        confirm.click();
        confirm.click();
      });
      await React.act(async () => answer({ outcome: "reset" }));
    });
    assert.deepEqual(sent, [["codex", "first", undefined, true]]);
  });

  void it("asks to allow the engine's read of a built-in CLI's account", async () => {
    const allowed: unknown[][] = [];
    await inDom(async ({ show, click }) => {
      await show({
        report: withQuota("claude", { status: "needs_access", windows: [], engine_access: true }),
        onAllowUsage: (...args) => Promise.resolve(allowed.push(args) > 0),
      });
      await click("localUsage.allowAccess");
    });
    assert.deepEqual(allowed, [["claude", "first", true]]);
  });

  void it("allows the read of the picked CLI with the button", async () => {
    for (const [id, name] of [["acp:kimi-code", "Kimi Code"], ["acp:qwen-code", "Qwen Code"]] as const) {
      const allowed: string[] = [];
      const entry: ProviderUsageEntry = {
        id,
        name,
        usage_key: null,
        needs_access: true,
        renews_sign_in: true,
        quota: { status: "needs_access", windows: [] },
      };
      await inDom(async ({ show, container }) => {
        const onAllowUsage = (allow: string) => Promise.resolve(allowed.push(allow) > 0);
        await show({ report: { ...report, providers: [entry] }, tokens: tokens(), onAllowUsage });
        await openPicker();
        await pick(name);
        assert.match(container.textContent ?? "", /localUsage\.allowAccessNote/);
        const button = [...container.querySelectorAll("button")].find((item) =>
          item.textContent?.includes("localUsage.allowAccess"),
        );
        assert.ok(button);
        await React.act(async () => button.click());
      });
      assert.deepEqual(allowed, [id]);
    }
  });
});

void describe("LocalCliUsageView has one layout for every CLI", () => {
  const added = (quota: ProviderUsageEntry["quota"]): ProviderUsageEntry => ({
    id: "acp:kilo",
    name: "Claude Code",
    usage_key: null,
    needs_access: false,
    quota,
  });
  /** The markup of the limits: the last child of the view, as no token report is given. */
  const limits = (container: HTMLElement) => container.firstElementChild!.lastElementChild!.innerHTML;

  const windows = [
    { window: "5h" as const, used_percent: 41, resets_at: "2026-11-03T12:00:00+00:00" },
    { window: "7d" as const, used_percent: 85, resets_at: null },
  ];
  const models = [{ name: "Opus weekly", used_percent: 12, resets_at: null }];
  const cases = {
    bars: { status: "ok", windows, models },
    empty: { status: "ok", windows: [] },
    "signed out": { status: "reconnect", windows: [] },
    failed: { status: "unavailable", windows: [] },
  } as const;
  for (const [name, quota] of Object.entries(cases)) {
    void it(`draws the same markup for a built-in CLI and an added provider: ${name}`, async () => {
      const plain = { ...quota, windows: [...quota.windows], models: "models" in quota ? [...quota.models] : [] };
      const claude = withQuota("claude", { ...plain, account: null });
      await inDom(async ({ show, container }) => {
        const onOpenCli = () => {};
        await show({ report: { ...claude, providers: [added(plain)] }, onOpenCli });
        const builtIn = limits(container);
        await openPicker();
        const rows = [...document.querySelectorAll('[role="option"], [role^="menuitem"]')];
        assert.equal(
          rows.filter((row) => row.textContent?.includes("wizard.step.sign_in")).length,
          name === "signed out" ? 2 : 0,
        );
        await React.act(async () => (rows.at(-1) as HTMLElement).click());
        assert.ok(builtIn.length > 100);
        assert.equal(limits(container), builtIn);
      });
    });
  }

  void it("opens the settings of a signed-out added provider", async () => {
    const opened: string[] = [];
    await inDom(async ({ show, container }) => {
      const kilo = { ...added({ status: "reconnect", windows: [] }), name: "Kilo" };
      await show({ report: { ...report, providers: [kilo] }, onOpenCli: (id: string) => opened.push(id) });
      await openPicker();
      await pick("Kilo");
      const button = [...container.querySelectorAll("button")].find((item) =>
        item.textContent?.includes("localUsage.openCliSettings"),
      );
      assert.ok(button);
      await React.act(async () => button.click());
    });
    assert.deepEqual(opened, ["acp:kilo"]);
  });
});

void describe("LocalCliUsageView review fixes", () => {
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

void describe("the resets and the access that the local chat engine handles", () => {
  /** Answer each request with `reply`, and return the ones that a user's action sent. */
  const withServer = async (
    reply: (path: string) => Response | Promise<Response>,
    steps: () => Promise<void>,
  ): Promise<Array<{ path: string; body: unknown }>> => {
    const sent: Array<{ path: string; body: unknown }> = [];
    const realFetch = globalThis.fetch;
    await inDom(async () => {
      Object.assign(window, { __APP_ENV__: { apiUrl: "https://api.example.test", localMode: true } });
      globalThis.fetch = async (input, init) => {
        const { pathname } = new URL(input instanceof Request ? input.url : String(input));
        if (/redeemReset|\/reset$|setUsageAccess/.test(pathname))
          sent.push({ path: pathname, body: JSON.parse(String(init?.body)) });
        return reply(pathname);
      };
      try {
        await steps();
      } finally {
        globalThis.fetch = realFetch;
      }
    });
    return sent;
  };
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  const redeem = "/local/engine/v1/usage/redeemReset";

  void it("joins a second reset of the account to the one that runs", async () => {
    const sent = await withServer(
      (path) => json(path === redeem ? { result: { outcome: "reset", warning: "late" } } : { state: "off" }),
      async () => {
        const both = await Promise.all([redeemReset("codex", "work", undefined, true), redeemReset("codex", "work", undefined, true)]);
        assert.deepEqual(both, Array(2).fill({ outcome: "reset", reason: "limitsUnconfirmed" }));
      },
    );
    assert.deepEqual(sent, [{ path: redeem, body: { args: ["codex-work", null] } }]);
  });

  void it("asks the same path again after an unclear answer, also when the offer moved to the other one", async () => {
    let fails = true;
    const sent = await withServer(
      (path) => {
        if (path !== redeem) return json(path.endsWith("/reset") ? { outcome: "reset" } : { state: "off" });
        return fails ? json({ error: { code: "failed", message: "No answer" } }, 502) : json({ result: { outcome: "alreadyRedeemed", warning: null } });
      },
      async () => {
        assert.deepEqual(await redeemReset("claude", "first", "grant", true), { outcome: "error" });
        fails = false;
        assert.deepEqual(await redeemReset("claude", "first", "grant"), { outcome: "alreadyRedeemed" });
        assert.deepEqual(await redeemReset("claude", "first", "grant"), { outcome: "reset" });
      },
    );
    const engine = { path: redeem, body: { args: ["claudeAgent", "grant"] } };
    assert.deepEqual(sent, [engine, engine, { path: "/local/cli-usage/claude/reset", body: { account: "first", credit: "grant" } }]);
  });

  void it("stores the user's allow on the picked account, and says when it could not", async () => {
    let status = 200;
    const sent = await withServer(
      (path) => (path.endsWith("setUsageAccess") ? json({ result: null }, status) : json({ state: "off" })),
      async () => {
        assert.equal(await allowEngineUsage("claude-code", "work"), true);
        status = 502;
        assert.equal(await allowEngineUsage("claude-code", "work"), false);
      },
    );
    assert.deepEqual(sent[0], { path: "/local/engine/v1/providers/setUsageAccess", body: { args: ["claudeAgent-work", "allowed"] } });
  });
});

void describe("TokenUsageBlocks", () => {
  void it("leaves a hidden model out of the figures, keeps the choice and shows all again", async () => {
    const report = {
      ...tokenReport,
      buckets: [
        bucket("claude", "claude-opus", "2026-11-03", 1.5, 1000),
        bucket("claude", "claude-sonnet", "2026-11-04", 0.25, 200),
      ],
    };
    const usage = providerUsage(report, "claude");
    await inDom(async ({ mount, click, container }) => {
      const show = (key: string) =>
        mount(
          <TokenUsageBlocks
            key={key}
            usage={usage}
            report={report}
            color="red"
            name="Claude"
            locale="en"
            loading={false}
          />,
        );
      const models = () =>
        [...container.querySelectorAll("table.no-copy-underline tbody span.truncate")].map((cell) => cell.textContent);
      const cost = () => container.querySelector("dl dd")!.textContent!;
      await show("first");
      assert.deepEqual(models(), ["claude-opus", "claude-sonnet"]);
      const whole = cost();
      await click(formatMsg("shared.excel_filter.filter_column", { label: "localUsage.col.model" }));
      const option = [...document.querySelectorAll("label")].find(
        (label) => label.textContent === "claude-opus",
      )!;
      await React.act(async () => option.querySelector("input")!.click());
      await click("shared.excel_filter.apply");
      assert.deepEqual(models(), ["claude-sonnet"]);
      assert.notEqual(cost(), whole);
      // A new mount reads the choice of this device again.
      await show("second");
      assert.deepEqual(models(), ["claude-sonnet"]);
      await click("localUsage.filter.showAll");
      assert.deepEqual(models(), ["claude-opus", "claude-sonnet"]);
    });
  });
});
