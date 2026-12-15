import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import test from "node:test";

const srcUrl = new URL("../../../", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    return nextResolve(specifier, context);
  },
});

const {
  runEstimateLabelKey,
  usageChargedKey,
  usageCostNoteKey,
  isLocalModelRefusal,
  KEY_RETRY_MAX_MS,
  keyRetryDelayMs,
  LOCAL_MODEL_REFUSED_CODE,
  menuPickState,
  MENU_GROUP_LABELS,
  menuModelGroup,
  otherSidePick,
  isOpenRouterModelId,
  replacedPickEffort,
  RETIRED_AUTO_MODEL,
  SUBSCRIPTION_HARNESSES,
  subscriptionModels,
  subscriptionProposer,
  webAgentModel,
  webMenuModels,
} = await import("./local-models.ts");
const {
  CLI_PROVIDERS,
  hostCliPatch,
  hostCliValue,
  isCliProvider,
  SUBSCRIPTION_CLIS,
  subscriptionFromPick,
  subscriptionPick,
  withSupportedHostCli,
} = await import("../../../shared/lib/cli-providers.ts");

test("Droid is not a CLI choice, even when an older backend still reports it", () => {
  assert.deepEqual(CLI_PROVIDERS, ["codex", "claude", "antigravity"]);
  assert.equal(isCliProvider("droid"), false);
  assert.equal(hostCliValue("droid"), "default");
  assert.deepEqual(hostCliPatch("droid", "full_access"), {
    host_cli: undefined,
    host_permission: undefined,
    host_cli_auto: undefined,
  });
});

test("the proposer host CLI select starts at workspace only, sends null for off and no pick for the default", () => {
  assert.deepEqual(hostCliPatch("codex", undefined), {
    host_cli: "codex",
    host_permission: "workspace_only",
    host_cli_auto: undefined,
  });
  assert.deepEqual(hostCliPatch("claude", "full_access"), {
    host_cli: "claude",
    host_permission: "full_access",
    host_cli_auto: undefined,
  });
  // An explicit null keeps the sandboxed proposer; the backend fills only a missing pick.
  const off = hostCliPatch("off", "full_access");
  assert.deepEqual(off, { host_cli: null, host_permission: undefined, host_cli_auto: undefined });
  assert.equal(
    JSON.stringify(withSupportedHostCli({ harness: "codex", ...off })),
    '{"harness":"codex","host_cli":null}',
  );
  const engineDefault = hostCliPatch("default", "full_access");
  assert.deepEqual(engineDefault, {
    host_cli: undefined,
    host_permission: undefined,
    host_cli_auto: undefined,
  });
  assert.equal(
    JSON.stringify(withSupportedHostCli({ harness: "codex", ...engineDefault })),
    '{"harness":"codex"}',
  );
});

test("Antigravity hosts the proposer (SKY-1145)", () => {
  assert.equal(isCliProvider("antigravity"), true);
  assert.equal(hostCliValue("antigravity"), "antigravity");
  assert.equal(hostCliValue(null), "off");
  assert.equal(hostCliValue(undefined), "default");
  assert.deepEqual(hostCliPatch("antigravity", "full_access"), {
    host_cli: "antigravity",
    host_permission: "full_access",
    host_cli_auto: undefined,
  });
  const picked = { harness: "codex", host_cli: "antigravity", host_permission: "full_access" } as const;
  assert.deepEqual(withSupportedHostCli(picked), picked);
});
test("picking a host CLI clears the server's filled-in mark, so the server keeps the pick", () => {
  // A proposer that still holds the mark, as a stored run or an old draft has it (SKY-753).
  const proposer = { harness: "codex", host_cli: "codex", host_cli_auto: true } as const;
  for (const value of ["claude", "codex", "off", "default"]) {
    const merged = { ...proposer, ...hostCliPatch(value, undefined) };
    assert.equal(JSON.stringify(withSupportedHostCli(merged)).includes("host_cli_auto"), false, value);
  }
});

test("the run detail hides the model estimate for BYOK and local runs", () => {
  assert.equal(runEstimateLabelKey("byok", false), null);
  assert.equal(runEstimateLabelKey("managed", false), "submit.summary.estimate_cost");
  assert.equal(runEstimateLabelKey(null, false), "submit.summary.estimate_cost");
  assert.equal(runEstimateLabelKey("byok", true), null);
  assert.equal(runEstimateLabelKey("managed", true), null);
  assert.equal(runEstimateLabelKey(null, true), null);
});

test("the usage tab names no Skynet charge in local mode", () => {
  assert.equal(usageChargedKey(false), "usage_tab.charged");
  assert.equal(usageChargedKey(true), "usage_tab.charged_local");
});

test("the local usage note says nothing was billed only for a host CLI subscription run", () => {
  const row = (patch: Partial<Parameters<typeof usageCostNoteKey>[1][number]> = {}) => ({
    billing: "skynet",
    charged_cents: 0,
    provider_cents: null,
    calls: 12,
    unpriced_calls: 0,
    ...patch,
  });
  const done = { final: true };
  const subscription = [row(), row({ calls: 3 })];
  const ownKey = [row({ billing: "byok", charged_cents: 1, provider_cents: 14 })];
  const mixed = [row(), ...ownKey];
  const credits = [row(), row({ calls: 0, charged_cents: 5 })];
  assert.equal(usageCostNoteKey(true, subscription, done), "usage_tab.subscription_note_local");
  assert.equal(usageCostNoteKey(true, ownKey, done), "usage_tab.api_rates_note_local");
  assert.equal(usageCostNoteKey(true, mixed, done), "usage_tab.api_rates_note_local");
  assert.equal(usageCostNoteKey(true, credits, done), null);
  assert.equal(usageCostNoteKey(true, [row({ billing: "byok", unpriced_calls: 12 })], done), null);
  assert.equal(usageCostNoteKey(true, [row({ calls: 0 })], done), null);
  assert.equal(usageCostNoteKey(true, [], done), null);
  for (const rows of [subscription, ownKey, mixed, credits]) {
    assert.equal(usageCostNoteKey(false, rows, done), null);
  }
});

test("the local subscription note waits for a final whole-run view", () => {
  const row = {
    billing: "skynet",
    charged_cents: 0,
    provider_cents: null,
    calls: 12,
    unpriced_calls: 0,
  };
  assert.equal(usageCostNoteKey(true, [row], { final: false }), null);
  const ownKey = { ...row, billing: "byok", provider_cents: 14 };
  assert.equal(
    usageCostNoteKey(true, [ownKey], { final: false }),
    "usage_tab.api_rates_note_local",
  );
});

test("a final subscription run with an API-rate amount gets the API-rates subscription note", () => {
  const row = {
    billing: "subscription",
    charged_cents: 0,
    provider_cents: null,
    api_rate_cents: 3.2,
    calls: 12,
    unpriced_calls: 0,
  };
  const done = { final: true };
  assert.equal(usageCostNoteKey(true, [row], done), "usage_tab.subscription_api_rates_note_local");
  // A row without calls needs no price.
  assert.equal(
    usageCostNoteKey(true, [row, { ...row, api_rate_cents: null, calls: 0 }], done),
    "usage_tab.subscription_api_rates_note_local",
  );
  assert.equal(
    usageCostNoteKey(true, [{ ...row, api_rate_cents: null }], done),
    "usage_tab.subscription_note_local",
  );
  assert.equal(usageCostNoteKey(true, [row], { final: false }), null);
  assert.equal(usageCostNoteKey(false, [row], done), null);
});

test("a subscription run with an unpriced model shows no partial API-rate amount", () => {
  const priced = {
    billing: "subscription",
    charged_cents: 0,
    provider_cents: null,
    api_rate_cents: 3.2,
    calls: 12,
    unpriced_calls: 0,
  };
  const unpriced = { ...priced, api_rate_cents: null, calls: 4 };
  const done = { final: true };
  assert.equal(
    usageCostNoteKey(true, [priced, unpriced], done),
    "usage_tab.subscription_note_local",
  );
  assert.equal(
    usageCostNoteKey(true, [unpriced, priced], done),
    "usage_tab.subscription_note_local",
  );
});


test("the local English texts name no fee and no Skynet charge", () => {
  const en = JSON.parse(
    readFileSync(new URL("../../../../../i18n/locales/ui/en.json", import.meta.url), "utf8"),
  ) as Record<string, string>;
  for (const key of [
    "usage_tab.charged_local",
    "tooltip.usage_tab.charged_local",
    "usage_tab.api_rates_note_local",
    "usage_tab.subscription_note_local",
    "usage_tab.subscription_api_rates_note_local",
    "usage_tab.api_rate",
    "tooltip.usage_tab.api_rate",
    "settings.keys.description_local",
  ]) {
    assert.ok(en[key], key);
    assert.doesNotMatch(en[key], /platform fee|term\.appName|Skynet/, key);
  }
});

type Catalog = NonNullable<Parameters<typeof webMenuModels>[0]>;

type Catalog = NonNullable<Parameters<typeof webMenuModels>[0]>;
type CatalogRow = Catalog[number];

const keyRow = (value: string, patch: Partial<CatalogRow> = {}): CatalogRow => ({
  value,
  label: value.split("/").slice(1).join("/"),
  provider: "openrouter",
  byok_provider: "openrouter",
  supports_thinking: true,
  reasoning_efforts: ["low", "medium", "high"],
  supports_vision: false,
  available: true,
  ...patch,
});

const values = (rows: CatalogRow[]) => rows.map((m) => m.value);

test("the model picker groups are Skynet credits and Bring your own key", () => {
  const row = (value: string, byok: string | null = null) => ({
    ...keyRow(value),
    byok_provider: byok,
  });
  assert.equal(menuModelGroup(row("anthropic/claude-sonnet-4.5")), "credits");
  assert.equal(menuModelGroup(row("openrouter/google/gemini-3-pro", "openrouter")), "byok");
  assert.deepEqual(MENU_GROUP_LABELS, {
    credits: "agent.model_menu.group_credits",
    byok: "agent.model_menu.group_byok",
    subscriptions: "agent.model_menu.group_subscriptions",
  });
});

test("My subscriptions lists only the signed-in CLIs, and each row names its CLI", () => {
  assert.deepEqual(subscriptionModels([]), []);
  const [row, ...rest] = subscriptionModels(["antigravity"]);
  assert.deepEqual(rest, []);
  assert.equal(row.value, subscriptionPick("antigravity"));
  assert.equal(row.available, true);
  assert.equal(subscriptionFromPick(row.value), "antigravity");
  // A catalog model id or a host CLI value is no subscription.
  assert.equal(subscriptionFromPick("antigravity"), null);
  assert.equal(subscriptionFromPick("subscription:gemini"), null);
  assert.equal(subscriptionFromPick(undefined), null);
});

test("a subscription pick runs the proposer in a box; any other pick drops it", () => {
  const hosted = { harness: "pi" as const, host_cli: "codex" as const, host_cli_auto: true };
  const onPlan = subscriptionProposer(hosted, subscriptionPick("antigravity"), {});
  assert.equal(onPlan.harness, "antigravity_cli");
  assert.equal(onPlan.subscription_cli, "antigravity");
  assert.equal(onPlan.host_cli, undefined);
  assert.equal(onPlan.host_cli_auto, undefined);

  const back = subscriptionProposer(onPlan, "claude", { host_cli: "claude" });
  assert.equal(back.subscription_cli, undefined);
  assert.equal(back.harness, undefined);
  assert.equal(back.host_cli, "claude");
  // A harness the user picked stays when the pick holds no subscription.
  assert.equal(subscriptionProposer(hosted, "off", { host_cli: null }).harness, "pi");
});

test("Claude and Codex subscriptions list with their own label and provider (SKY-1218)", () => {
  assert.deepEqual(SUBSCRIPTION_CLIS, ["antigravity", "claude", "codex"]);
  const rows = subscriptionModels(["codex", "claude", "antigravity"]);
  assert.deepEqual(
    rows.map(({ value, label, provider }) => [value, label, provider]),
    [
      ["subscription:antigravity", "Antigravity", "google"],
      ["subscription:claude", "Claude Code", "anthropic"],
      ["subscription:codex", "Codex", "openai"],
    ],
  );
  assert.equal(subscriptionFromPick("subscription:claude"), "claude");
  assert.equal(subscriptionFromPick("subscription:codex"), "codex");
});

test("each subscription pick sets its own harness, and dropping it clears only that harness", () => {
  assert.deepEqual(SUBSCRIPTION_HARNESSES, {
    antigravity: "antigravity_cli",
    claude: "claude_code",
    codex: "codex",
  });
  const hosted = { harness: "pi" as const, host_cli: "codex" as const };
  for (const cli of SUBSCRIPTION_CLIS) {
    const onPlan = subscriptionProposer(hosted, subscriptionPick(cli), {});
    assert.equal(onPlan.harness, SUBSCRIPTION_HARNESSES[cli]);
    assert.equal(onPlan.subscription_cli, cli);
    assert.equal(onPlan.host_cli, undefined);
    const back = subscriptionProposer(onPlan, "off", { host_cli: null });
    assert.equal(back.subscription_cli, undefined);
    assert.equal(back.harness, undefined);
  }
  // A codex harness that the user picked, with no subscription, stays.
  const routed = { harness: "codex" as const };
  assert.equal(subscriptionProposer(routed, "off", { host_cli: null }).harness, "codex");
});

test("a pick from the other side is hidden but kept; an omitted pick on its own side is stale", () => {
  const managedPick = "anthropic/claude-sonnet-4.5";
  const webPick = "openrouter/google/gemini-3-pro";
  const localRows = [keyRow("openrouter/openai/gpt-5")];
  const webRows = [keyRow(webPick)];

  assert.equal(otherSidePick(managedPick, "local"), true);
  assert.equal(otherSidePick(managedPick, "web"), false);
  assert.equal(otherSidePick(webPick, "local"), false);
  assert.equal(otherSidePick(webPick, "web"), false);
  assert.equal(otherSidePick(managedPick, undefined), false);
  for (const side of ["local", "web", undefined] as const) {
    assert.equal(otherSidePick(null, side), false);
    assert.equal(otherSidePick(RETIRED_AUTO_MODEL, side), false);
  }

  assert.deepEqual(menuPickState(managedPick, localRows, "local"), { unlisted: true, stale: false });
  // The Local menu lists only GPT-5, so a Gemini key pick is gone from its own side.
  assert.deepEqual(menuPickState(webPick, localRows, "local"), { unlisted: true, stale: true });
  assert.deepEqual(menuPickState("openrouter/x/gone", webRows, "web"), { unlisted: true, stale: true });
  assert.deepEqual(menuPickState(webPick, webRows, "web"), { unlisted: false, stale: false });
  assert.deepEqual(menuPickState(null, webRows, "web"), { unlisted: false, stale: false });
  // A list that still loads or failed never clears a pick; the other side's pick stays hidden.
  for (const rows of [[], undefined]) {
    assert.deepEqual(menuPickState(webPick, rows, "web"), { unlisted: false, stale: false });
    assert.deepEqual(menuPickState(webPick, rows, "local"), { unlisted: false, stale: false });
    assert.deepEqual(menuPickState(managedPick, rows, "local"), { unlisted: true, stale: false });
  }
  // The hosted web app has no side: an omitted pick is stale, whatever it names.
  assert.deepEqual(menuPickState(managedPick, webRows, undefined), { unlisted: true, stale: true });
});

const SONNET = "openrouter/anthropic/claude-sonnet-4.5";
const OPUS = "anthropic/claude-opus-4.1";
const MINI = "openrouter/openai/gpt-5-mini";
const webCatalog = (): Catalog => [
  keyRow(SONNET, { featured: true }),
  keyRow(OPUS, { byok_provider: null, provider: "anthropic", is_default: true }),
  keyRow(MINI),
  keyRow("openrouter/x/withdrawn", { available: false, featured: true }),
];

test("the Web menu lists the account's available models, default first, with a featured shortlist", () => {
  const catalog = webCatalog();
  const { models, allModels } = webMenuModels(catalog, null);
  assert.deepEqual(values(models), [OPUS, SONNET]);
  assert.deepEqual(values(allModels), [SONNET, OPUS, MINI]);
  // A pick outside the shortlist keeps its row; a pick the catalog does not list gets none.
  assert.deepEqual(values(webMenuModels(catalog, MINI).models), [OPUS, SONNET, MINI]);
  assert.deepEqual(values(webMenuModels(catalog, "openrouter/x/gone").models), [OPUS, SONNET]);
  assert.deepEqual(values(webMenuModels(catalog, "openrouter/x/withdrawn").models), [OPUS, SONNET]);
  // A catalog that flags no featured or default model is capped.
  const many = Array.from({ length: 80 }, (_, i) => keyRow(`openrouter/lab/model-${i}`));
  assert.equal(webMenuModels(many, null).models.length, 50);
  assert.equal(webMenuModels(many, null).allModels.length, 80);
  // A pick past the cap joins the capped list; it does not replace it.
  const late = webMenuModels(many, "openrouter/lab/model-70").models;
  assert.equal(late.length, 51);
  assert.equal(late.at(-1)!.value, "openrouter/lab/model-70");
  assert.deepEqual(webMenuModels(null, null), { models: [], allModels: [] });
  assert.deepEqual(webMenuModels(undefined, SONNET), { models: [], allModels: [] });
});

test("an OpenRouter-only Web menu lists only openrouter/<vendor>/<model> rows", () => {
  const catalog = [...webCatalog(), keyRow("openrouter/auto")];
  const { models, allModels } = webMenuModels(catalog, null, true);
  assert.deepEqual(values(allModels), [SONNET, MINI]);
  assert.deepEqual(values(models), [SONNET]);
});

test("a Web request sends the pick the catalog lists, else the menu's first row, as the chip shows", () => {
  const catalog = webCatalog();
  assert.equal(webAgentModel(MINI, catalog), MINI);
  assert.equal(webAgentModel(SONNET, catalog), SONNET);
  for (const pick of [
    null,
    RETIRED_AUTO_MODEL,
    "openrouter/x/gone",
    "openrouter/x/withdrawn",
  ]) {
    assert.equal(webAgentModel(pick, catalog), OPUS, String(pick));
  }
  assert.equal(webAgentModel(OPUS, catalog, true), SONNET);
  assert.equal(webAgentModel(null, catalog, true), SONNET);
  // No catalog yet: nothing is sent, and the backend runs its default model.
  assert.equal(webAgentModel(null, []), null);
  assert.equal(webAgentModel(SONNET, null), null);
  assert.equal(webAgentModel(SONNET, undefined), null);
});

test("a Web row with no effort slider is never listed or sent, since the composer drops it", () => {
  const plain = keyRow("openrouter/lab/plain", { is_default: true, supports_thinking: false });
  const catalog = [plain, ...webCatalog().filter((row) => !row.is_default)];
  const { models, allModels } = webMenuModels(catalog, null);
  assert.ok(!allModels.some((row) => row.value === plain.value));
  assert.deepEqual(values(models), [SONNET]);
  assert.equal(webAgentModel(null, catalog), SONNET);
  assert.equal(webAgentModel(plain.value, catalog), SONNET);
});


test("failed catalog loads retry with a growing, capped delay", () => {
  assert.equal(keyRetryDelayMs(0), 2_000);
  assert.equal(keyRetryDelayMs(1), 4_000);
  assert.ok(keyRetryDelayMs(2) > keyRetryDelayMs(1));
  assert.equal(keyRetryDelayMs(50), KEY_RETRY_MAX_MS);
});

test("only openrouter/<vendor>/<model> ids count as OpenRouter models", () => {
  assert.equal(isOpenRouterModelId("openrouter/google/gemini-3-pro"), true);
  assert.equal(isOpenRouterModelId("openrouter/google/"), false);
  assert.equal(isOpenRouterModelId("openrouter/auto"), false);
  assert.equal(isOpenRouterModelId("anthropic/claude-sonnet-4.5"), false);
  assert.equal(isOpenRouterModelId(null), false);
});

test("the local backend's no-model refusal has its own code", () => {
  assert.equal(isLocalModelRefusal(LOCAL_MODEL_REFUSED_CODE), true);
  assert.equal(isLocalModelRefusal("models.other"), false);
  assert.equal(isLocalModelRefusal(null), false);
});

test("a replaced pick's effort goes with the sent model only when that model takes it", () => {
  const rows = [
    keyRow("anthropic/claude-sonnet-4.5", {
      byok_provider: null,
      reasoning_efforts: ["low", "high"],
    }),
    keyRow("openrouter/mistral/small", { supports_thinking: false }),
  ];
  const sent = rows[0]!.value;
  const hidden = "openrouter/google/gemini-3-pro";
  assert.equal(replacedPickEffort("high", hidden, sent, rows), "high");
  assert.equal(replacedPickEffort("max", hidden, sent, rows), null);
  assert.equal(replacedPickEffort("high", hidden, "openrouter/mistral/small", rows), null);
  assert.equal(replacedPickEffort("high", hidden, "openrouter/x/unlisted", rows), null);
  // No model sent or no rows: the backend runs its default, which the chip does not name.
  assert.equal(replacedPickEffort("high", hidden, null, rows), null);
  assert.equal(replacedPickEffort("high", hidden, sent, null), null);
  // The pick ran as is, or there was no pick: the effort is sent as is.
  assert.equal(replacedPickEffort("max", sent, sent, rows), "max");
  assert.equal(replacedPickEffort("max", null, sent, rows), "max");
  assert.equal(replacedPickEffort("max", RETIRED_AUTO_MODEL, sent, rows), "max");
  assert.equal(replacedPickEffort(null, hidden, sent, rows), null);
});

test("no UI locale keeps the old My subscription or My OpenRouter key labels", () => {
  const en = JSON.parse(
    readFileSync(new URL("../../../../../i18n/locales/ui/en.json", import.meta.url), "utf8"),
  ) as Record<string, string>;
  assert.equal(en["agent.model_menu.group_credits"], "{term.appName} credits");
  assert.equal(en["agent.model_menu.group_own_key"], undefined);
  assert.equal(en["agent.model_menu.group_subscription"], undefined);
});

test("a proposer with a CLI the app does not offer sends no host CLI, and off stays null", () => {
  const stale = { harness: "codex", host_cli: "droid", host_permission: "full_access" } as const;
  assert.deepEqual(withSupportedHostCli(stale as never), { harness: "codex" });
  const kept = { harness: "codex", host_cli: "claude", host_permission: "workspace_only" } as const;
  assert.equal(withSupportedHostCli(kept), kept);
  const off = { harness: "codex" };
  assert.equal(withSupportedHostCli(off), off);
  assert.deepEqual(
    withSupportedHostCli({ harness: "codex", host_cli: null, host_permission: "full_access" }),
    { harness: "codex", host_cli: null },
  );
});
