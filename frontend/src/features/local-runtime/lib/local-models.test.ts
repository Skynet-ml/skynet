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
  usageCostNoteKey,
  isLocalModelRefusal,
  CLI_MODEL_DEFAULT,
  cliModelOptions,
  cliModelProposer,
  customEndpointCatalog,
  KEY_RETRY_MAX_MS,
  keyRetryDelayMs,
  LOCAL_MODEL_REFUSED_CODE,
  menuPickState,
  MENU_GROUP_LABELS,
  menuModelGroup,
  modelMentions,
  otherSidePick,
  hostCliCapabilityMap,
  hostCliCatalog,
  hostCliModeMap,
  hostCliProvider,
  isHostCliModelId,
  isOpenRouterModelId,
  localMenuModels,
  localRequestModel,
  openRouterKeyCatalog,
  ownKeyName,
  replacedPickEffort,
  RETIRED_AUTO_MODEL,
  SUBSCRIPTION_HARNESSES,
  subscriptionModels,
  subscriptionProposer,
  webAgentModel,
  webMenuModels,
} = await import("./local-models.ts");
const {
  HOST_CLI_PROVIDERS,
  SUBSCRIPTION_CLIS,
  SUBSCRIPTION_OFF,
  subscriptionFromPick,
  subscriptionPick,
} = await import("../../../shared/lib/cli-providers.ts");
const { supportsEffortSlider } = await import("../../../shared/lib/model-efforts.ts");

test("the run detail hides the model estimate for BYOK and local runs", () => {
  assert.equal(runEstimateLabelKey("byok", false), null);
  assert.equal(runEstimateLabelKey("managed", false), "submit.summary.estimate_cost");
  assert.equal(runEstimateLabelKey(null, false), "submit.summary.estimate_cost");
  assert.equal(runEstimateLabelKey("byok", true), null);
  assert.equal(runEstimateLabelKey("managed", true), null);
  assert.equal(runEstimateLabelKey(null, true), null);
});

test("the local usage note says nothing was billed only for a CLI subscription run", () => {
  const row = (patch: Partial<Parameters<typeof usageCostNoteKey>[1][number]> = {}) => ({
    charged_cents: 0,
    calls: 12,
    ...patch,
  });
  const done = { final: true, ownKey: false };
  const subscription = [row(), row({ calls: 3 })];
  const credits = [row(), row({ calls: 0, charged_cents: 5 })];
  assert.equal(usageCostNoteKey(true, subscription, done), "usage_tab.subscription_note_local");
  // A mixed run: the owner's key paid for some calls, so the subscription did not cover the run.
  assert.equal(usageCostNoteKey(true, subscription, { final: true, ownKey: true }), null);
  assert.equal(usageCostNoteKey(true, credits, done), null);
  assert.equal(usageCostNoteKey(true, [row({ calls: 0 })], done), null);
  assert.equal(usageCostNoteKey(true, [], done), null);
  for (const rows of [subscription, credits]) {
    assert.equal(usageCostNoteKey(false, rows, done), null);
  }
});

test("the local subscription note waits for a final whole-run view", () => {
  const row = { charged_cents: 0, calls: 12 };
  assert.equal(usageCostNoteKey(true, [row], { final: false, ownKey: false }), null);
  assert.equal(
    usageCostNoteKey(true, [row], { final: true, ownKey: false }),
    "usage_tab.subscription_note_local",
  );
});

test("a final subscription run with an API-rate amount gets the API-rates subscription note", () => {
  const row = { charged_cents: 0, api_rate_cents: 3.2, calls: 12 };
  const done = { final: true, ownKey: false };
  assert.equal(usageCostNoteKey(true, [row], done), "usage_tab.subscription_api_rates_note_local");
  assert.equal(usageCostNoteKey(true, [row], { final: true, ownKey: true }), null);
  // A row without calls needs no price.
  assert.equal(
    usageCostNoteKey(true, [row, { ...row, api_rate_cents: null, calls: 0 }], done),
    "usage_tab.subscription_api_rates_note_local",
  );
  assert.equal(
    usageCostNoteKey(true, [{ ...row, api_rate_cents: null }], done),
    "usage_tab.subscription_note_local",
  );
  assert.equal(usageCostNoteKey(true, [row], { final: false, ownKey: false }), null);
  assert.equal(usageCostNoteKey(false, [row], done), null);
});

test("a subscription run with an unpriced model shows no partial API-rate amount", () => {
  const priced = { charged_cents: 0, api_rate_cents: 3.2, calls: 12 };
  const unpriced = { ...priced, api_rate_cents: null, calls: 4 };
  const done = { final: true, ownKey: false };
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
    "usage_tab.subscription_note_local",
    "usage_tab.subscription_api_rates_note_local",
    "usage_tab.api_rate",
    "tooltip.usage_tab.api_rate",
  ]) {
    assert.ok(en[key], key);
    assert.doesNotMatch(en[key], /platform fee|term\.appName|Skynet/, key);
  }
});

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
  // A catalog model id or the off item is no subscription.
  assert.equal(subscriptionFromPick("antigravity"), null);
  assert.equal(subscriptionFromPick(SUBSCRIPTION_OFF), null);
  assert.equal(subscriptionFromPick("subscription:gemini"), null);
  assert.equal(subscriptionFromPick(undefined), null);
});

test("a subscription pick runs the proposer in a box; any other pick drops it", () => {
  const hosted = { harness: "pi" as const };
  const onPlan = subscriptionProposer(hosted, subscriptionPick("antigravity"));
  assert.equal(onPlan.harness, "antigravity_cli");
  assert.equal(onPlan.subscription_cli, "antigravity");

  const back = subscriptionProposer(onPlan, SUBSCRIPTION_OFF);
  assert.equal(back.subscription_cli, undefined);
  assert.equal(back.harness, undefined);
  // A harness the user picked stays when the pick holds no subscription.
  assert.equal(subscriptionProposer(hosted, SUBSCRIPTION_OFF).harness, "pi");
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
  const hosted = { harness: "pi" as const };
  for (const cli of SUBSCRIPTION_CLIS) {
    const onPlan = subscriptionProposer(hosted, subscriptionPick(cli));
    assert.equal(onPlan.harness, SUBSCRIPTION_HARNESSES[cli]);
    assert.equal(onPlan.subscription_cli, cli);
    const back = subscriptionProposer(onPlan, SUBSCRIPTION_OFF);
    assert.equal(back.subscription_cli, undefined);
    assert.equal(back.harness, undefined);
  }
  // A codex harness that the user picked, with no subscription, stays.
  const routed = { harness: "codex" as const };
  assert.equal(subscriptionProposer(routed, SUBSCRIPTION_OFF).harness, "codex");
});

test("a CLI model pick sets the proposer's subscription_model; the default item clears it (SKY-1190)", () => {
  const onPlan = subscriptionProposer({}, subscriptionPick("codex"));
  const picked = cliModelProposer(onPlan, "gpt-6.3-astra");
  assert.equal(picked.subscription_model, "gpt-6.3-astra");
  assert.equal(picked.subscription_cli, "codex");
  assert.equal(cliModelProposer(picked, CLI_MODEL_DEFAULT).subscription_model, undefined);

  // The same subscription keeps its model; another subscription or none drops it,
  // because the server refuses a model without a subscription.
  assert.equal(
    subscriptionProposer(picked, subscriptionPick("codex")).subscription_model,
    "gpt-6.3-astra",
  );
  assert.equal(
    subscriptionProposer(picked, subscriptionPick("claude")).subscription_model,
    undefined,
  );
  assert.equal(subscriptionProposer(picked, SUBSCRIPTION_OFF).subscription_model, undefined);
});

test("the CLI model menu keeps a saved model the CLI no longer lists (SKY-1190)", () => {
  const models = [
    { id: "gpt-6.3-astra", label: "GPT-6.3 Astra" },
    { id: "gpt-6.1-sol", label: "GPT-6.1 Sol" },
  ];
  assert.deepEqual(cliModelOptions(models, "gpt-6.1-sol"), models);
  assert.deepEqual(cliModelOptions(models, null), models);
  assert.deepEqual(cliModelOptions(models, "gpt-5-old"), [
    ...models,
    { id: "gpt-5-old", label: "gpt-5-old" },
  ]);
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

  assert.deepEqual(menuPickState(managedPick, localRows, "local"), {
    unlisted: true,
    stale: false,
  });
  // The Local menu lists only GPT-5, so a Gemini key pick is gone from its own side.
  assert.deepEqual(menuPickState(webPick, localRows, "local"), { unlisted: true, stale: true });
  assert.deepEqual(menuPickState("openrouter/x/gone", webRows, "web"), {
    unlisted: true,
    stale: true,
  });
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
  for (const pick of [null, RETIRED_AUTO_MODEL, "openrouter/x/gone", "openrouter/x/withdrawn"]) {
    assert.equal(webAgentModel(pick, catalog), OPUS, String(pick));
  }
  assert.equal(webAgentModel(OPUS, catalog, true), SONNET);
  assert.equal(webAgentModel(null, catalog, true), SONNET);
  // No catalog yet: nothing is sent, and the backend runs its default model.
  assert.equal(webAgentModel(null, []), null);
  assert.equal(webAgentModel(SONNET, null), null);
  assert.equal(webAgentModel(SONNET, undefined), null);
});

test("a Web row with no effort control is listed and sent like any other row", () => {
  const plain = keyRow("openrouter/lab/plain", { is_default: true, supports_thinking: false });
  const catalog = [plain, ...webCatalog().filter((row) => !row.is_default)];
  const { allModels } = webMenuModels(catalog, null);
  assert.ok(allModels.some((row) => row.value === plain.value));
  assert.equal(webAgentModel(plain.value, catalog), plain.value);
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

test("the host CLI's models fill the Local menu, and its pick stays only on the Local side", () => {
  const rows = hostCliCatalog([
    {
      value: "claude-code/claude-opus-5-5",
      label: "Opus 5.5",
      provider: "anthropic",
      reasoning_efforts: ["low", "high"],
    },
    {
      value: "claude-code/claude-haiku-5-5",
      label: "Haiku 5.5",
      provider: "anthropic",
      reasoning_efforts: ["low"],
    },
    {
      value: "codex-cli/gpt-6.3-astra",
      label: "GPT-6.3 Astra",
      provider: "openai",
      reasoning_efforts: ["low"],
    },
  ]);
  const haiku = "claude-code/claude-haiku-5-5";

  assert.equal(isHostCliModelId(haiku), true);
  assert.equal(isHostCliModelId("codex-cli/gpt-6.3-astra"), true);
  assert.equal(isHostCliModelId("openrouter/anthropic/claude-haiku-5.5"), false);
  assert.deepEqual(
    rows.map((row) => row.provider),
    ["anthropic", "anthropic", "openai"],
  );
  assert.equal(otherSidePick("codex-cli/gpt-6.3-astra", "web"), true);
  // The Local side passes openRouterOnly; the CLI rows still list, default first.
  assert.deepEqual(
    webMenuModels(rows, null, true).models.map((row) => row.value),
    ["claude-code/claude-opus-5-5", haiku, "codex-cli/gpt-6.3-astra"],
  );
  assert.equal(webAgentModel(haiku, rows), haiku);
  assert.equal(webAgentModel("openrouter/openai/gpt-5", rows), "claude-code/claude-opus-5-5");
  assert.equal(replacedPickEffort("high", "openrouter/openai/gpt-5", haiku, rows), null);
  assert.equal(replacedPickEffort("low", "openrouter/openai/gpt-5", haiku, rows), "low");

  assert.equal(otherSidePick(haiku, "local"), false);
  assert.equal(otherSidePick(haiku, "web"), true);
  assert.deepEqual(menuPickState(haiku, rows, "local"), { unlisted: false, stale: false });
  // The chat's account does not have the model: the pick stays, and Send refuses it.
  assert.deepEqual(menuPickState("codex-cli/other-account-only", rows, "local"), {
    unlisted: false,
    stale: false,
  });
  assert.deepEqual(menuPickState(haiku, [keyRow("openrouter/openai/gpt-5")], "web"), {
    unlisted: true,
    stale: false,
  });
});

test("host CLI rows show the name from the CLI's own picker, not the slug", async () => {
  const { modelDisplayName } = await import("../../../shared/lib/model-provider.ts");
  const rows = hostCliCatalog([
    {
      value: "claude-code/claude-opus-5-5",
      label: "Opus 5.5",
      provider: "anthropic",
      reasoning_efforts: ["high"],
    },
    { value: "codex-cli/gpt-6-luna", label: "GPT-6 Luna", provider: "openai", reasoning_efforts: ["high"] },
  ]);
  assert.equal(modelDisplayName("claude-code/claude-opus-5-5", rows), "Opus 5.5");
  assert.equal(modelDisplayName("codex-cli/gpt-6-luna", rows), "GPT-6 Luna");
});

test("every local CLI's model ids count as host CLI ids, by provider id", () => {
  const ids = [
    "claude-code",
    "codex-cli",
    "antigravity",
    "kiro",
    "copilot",
    "opencode",
    "pi",
    "muse",
    "fx",
    "cursor",
  ];
  assert.deepEqual(Object.keys(HOST_CLI_PROVIDERS), ids);
  for (const id of ids) {
    assert.equal(isHostCliModelId(`${id}/some-model`), true, id);
    assert.equal(hostCliProvider(`${id}/some-model`), id);
  }
  assert.equal(HOST_CLI_PROVIDERS.copilot, "GitHub Copilot");
  assert.equal(isHostCliModelId("nobody/some-model"), false);
  // A public ACP registry agent the backend lists is a host CLI too.
  assert.equal(hostCliProvider("acp:goose/default"), "acp:goose");
  assert.equal(isHostCliModelId("acp:/default"), false);
  assert.equal(isHostCliModelId("opencode"), false);
  assert.equal(isHostCliModelId("toString/x"), false);
  assert.equal(isHostCliModelId("openrouter/anthropic/claude-haiku-5.5"), false);
  assert.equal(hostCliProvider(null), null);
});

test("two CLIs that offer one model name their CLI; a unique label stays as is", () => {
  const rows = hostCliCatalog([
    { value: "claude-code/claude-opus-5-5", label: "Opus 5.5", provider: "anthropic", reasoning_efforts: [] },
    { value: "copilot/claude-opus-5-5", label: "Opus 5.5", provider: "anthropic", reasoning_efforts: [] },
    { value: "antigravity/gemini-4-pro", label: "Gemini 4 Pro", provider: "google", reasoning_efforts: [] },
  ]);
  assert.deepEqual(
    rows.map((row) => row.display_name),
    ["Opus 5.5 · Claude Code", "Opus 5.5 · GitHub Copilot", "Gemini 4 Pro"],
  );
  assert.deepEqual(
    rows.map((row) => row.is_default),
    [true, false, false],
  );
});

test("host CLI capabilities gate effort and fast mode, and an older backend keeps both", () => {
  const rows = [
    {
      value: "codex-cli/gpt-6",
      label: "GPT-6",
      provider: "openai",
      reasoning_efforts: ["low", "high"],
      capabilities: ["effort", "fast_mode", "plan_mode"],
    },
    {
      value: "pi/model",
      label: "Pi model",
      provider: "pi",
      reasoning_efforts: ["low"],
      capabilities: ["interrupt"],
    },
    { value: "kiro/model", label: "Kiro model", provider: "kiro", reasoning_efforts: ["low"] },
  ];
  const [codex, pi, kiro] = hostCliCatalog(rows);
  assert.deepEqual(
    [codex?.supports_thinking, codex?.reasoning_efforts, codex?.supports_fast],
    [true, ["low", "high"], true],
  );
  assert.deepEqual([pi?.supports_thinking, pi?.reasoning_efforts, pi?.supports_fast], [false, [], false]);
  assert.deepEqual([kiro?.supports_thinking, kiro?.reasoning_efforts, "supports_fast" in (kiro ?? {})], [
    true,
    ["low"],
    false,
  ]);
  const caps = hostCliCapabilityMap(rows);
  assert.deepEqual([...(caps.get("codex-cli/gpt-6") ?? [])], ["effort", "fast_mode", "plan_mode"]);
  assert.equal(caps.has("kiro/model"), false);
});

test("a host CLI model keeps only the known chat modes that its CLI lists", () => {
  const row = { label: "Kiro", provider: "kiro", reasoning_efforts: [] };
  const modes = hostCliModeMap([
    { ...row, value: "kiro/a", modes: ["full_access", "supervised", "other"] },
    { ...row, value: "kiro/old" },
  ]);
  assert.deepEqual(modes.get("kiro/a"), ["supervised", "full_access"]);
  assert.equal(modes.has("kiro/old"), false);
});

test("the picker lists a registry agent and names a CLI by the backend's label", () => {
  const rows = hostCliCatalog([
    {
      value: "acp:goose/default",
      label: "Default",
      provider: "acp:goose",
      provider_label: "Goose",
      reasoning_efforts: [],
    },
    { value: "acp:auggie/default", label: "Default", provider: "acp:auggie", provider_label: "Auggie", reasoning_efforts: [] },
    { value: "pi/m", label: "M", provider: "pi", reasoning_efforts: [] },
    { value: "fx/m", label: "M", provider: "fx", reasoning_efforts: [] },
  ]);
  assert.deepEqual(
    rows.map((row) => row.display_name),
    ["Default · Goose", "Default · Auggie", "M · Pi", "M · fx"],
  );
  // The Local side keeps the registry rows, so the menu shows them.
  const { allModels } = webMenuModels(rows, null, true);
  assert.deepEqual(
    allModels.map((row) => row.value),
    ["acp:goose/default", "acp:auggie/default", "pi/m", "fx/m"],
  );
  assert.equal(otherSidePick("acp:goose/default", "local"), false);
  assert.equal(otherSidePick("acp:goose/default", "web"), true);
});

test("the Local menu adds the Mac's custom-endpoint models next to its OpenRouter key rows", () => {
  // The backend keys a custom endpoint's row id with its provider.
  const silk = "silk::openai/silk-large";
  const plainSilk = { reasoning_efforts: [], supports_thinking: false };
  const catalog = {
    providers: [
      { slug: "silk", label: "Silk", default_base_url: "https://api.silk.example/v1", has_env_key: true },
      { slug: "openai", label: "OpenAI", has_env_key: true },
      { slug: "azure", label: "Azure", default_base_url: "https://x.example", data_center: "eu", has_env_key: true },
    ],
    models: [
      keyRow(silk, { provider: "silk", byok_provider: "silk", ...plainSilk }),
      keyRow("silk::openai/silk-gone", { provider: "silk", byok_provider: "silk", available: false, ...plainSilk }),
      keyRow("openai/gpt-5", { provider: "openai", byok_provider: "openai" }),
      keyRow("azure/gpt-5", { provider: "azure", byok_provider: "azure" }),
    ],
  } as Parameters<typeof customEndpointCatalog>[0];
  const custom = customEndpointCatalog(catalog);
  assert.deepEqual(values(custom), [silk]);
  assert.equal(customEndpointCatalog(null).length, 0);
  // A direct Anthropic key and an OpenRouter key also have a base URL and no
  // data center, but their plain ids are not custom rows.
  const builtIn = customEndpointCatalog({
    providers: [
      { slug: "anthropic", label: "Anthropic", default_base_url: "https://api.anthropic.com", has_env_key: true },
      { slug: "openrouter", label: "OpenRouter", default_base_url: "https://openrouter.ai/api/v1", has_env_key: true },
    ],
    models: [
      keyRow("anthropic/claude-sonnet-4-5", { provider: "anthropic", byok_provider: "anthropic", ...plainSilk }),
      keyRow("openrouter/lab/plain", { provider: "openrouter", byok_provider: "openrouter", ...plainSilk }),
    ],
  } as Parameters<typeof customEndpointCatalog>[0]);
  assert.deepEqual(builtIn, []);
  // A model the endpoint did not declare as thinking gets no Thinking and no effort.
  assert.equal(custom[0].supports_thinking, false);
  assert.deepEqual(custom[0].reasoning_efforts, []);
  assert.equal(supportsEffortSlider(custom[0]), false);
  // A declared thinking model keeps the levels the backend sends.
  const declared = { provider: "silk", byok_provider: "silk", supports_thinking: true };
  const thinker = customEndpointCatalog({
    ...catalog,
    models: [keyRow(silk, { ...declared, reasoning_efforts: ["low", "medium", "high"] })],
  });
  assert.equal(thinker[0].supports_thinking, true);
  assert.deepEqual(thinker[0].reasoning_efforts, ["low", "medium", "high"]);
  assert.equal(supportsEffortSlider(thinker[0]), true);
  // A thinking flag with no levels is not enough: the slider needs the levels.
  const flagOnly = customEndpointCatalog({
    ...catalog,
    models: [keyRow(silk, { ...declared, reasoning_efforts: [] })],
  });
  assert.equal(flagOnly[0].supports_thinking, false);

  // The custom row names its key by the endpoint's own name.
  assert.equal(ownKeyName(custom[0]), "Silk");

  const menu = localMenuModels(null, custom, [keyRow(SONNET, { byok_provider: null, featured: true })]);
  assert.deepEqual(values(menu), [silk, SONNET]);

  // The Local menu holds the custom pick, so it is neither hidden nor stale there.
  assert.equal(otherSidePick(silk, "local"), true);
  assert.equal(otherSidePick(silk, "web"), true);
  assert.deepEqual(menuPickState(silk, menu, "local"), { unlisted: false, stale: false });

  // Key rows alone do not clear a pick while the other lists still load.
  const early = localMenuModels(null, custom, null);
  assert.deepEqual(values(early), [silk]);
  for (const pick of [SONNET, "claude-code/opus"]) {
    assert.deepEqual(menuPickState(pick, early, "local"), { unlisted: false, stale: false });
  }
  assert.deepEqual(menuPickState("openrouter/x/gone", menu, "local"), {
    unlisted: true,
    stale: true,
  });
});

// SKY-1361: Managed and the OpenRouter key can list one model, each under its own id.
test("the Local menu lists CLIs, then keys, then Managed, with one model under two ids", () => {
  const catalog = {
    providers: [{ slug: "openrouter", label: "OpenRouter", has_env_key: true }],
    models: [
      keyRow(SONNET),
      keyRow(MINI, { available: false }),
      keyRow("openai/gpt-5", { provider: "openai", byok_provider: "openai" }),
    ],
  } as Parameters<typeof openRouterKeyCatalog>[0];
  const keyed = `openrouter::${SONNET}`;
  const keys = openRouterKeyCatalog(catalog);
  assert.deepEqual(values(keys), [keyed]);
  assert.equal(keys[0].byok_provider, "openrouter");
  assert.equal(ownKeyName(keys[0]), "OpenRouter");
  assert.deepEqual(openRouterKeyCatalog(null), []);

  const cli = hostCliCatalog([
    { value: "claude-code/opus", label: "Opus", provider: "anthropic", reasoning_efforts: ["low", "high"] },
  ]);
  const hosted = [
    keyRow(MINI, { byok_provider: null }),
    keyRow(SONNET, { byok_provider: null, featured: true }),
    // The web account's own keys run on the web, not on this Mac.
    keyRow("openrouter/lab/web-key", { byok_provider: "openrouter" }),
  ];
  const rows = localMenuModels(cli, keys, hosted);
  assert.deepEqual(values(rows), ["claude-code/opus", keyed, SONNET, MINI]);
  assert.equal(menuModelGroup(rows[1]), "byok");
  assert.equal(menuModelGroup(rows[2]), "credits");

  // With no linked account there is no Managed row.
  assert.deepEqual(values(localMenuModels(cli, keys, null)), ["claude-code/opus", keyed]);

  // A plain id saved before SKY-1361 keeps its key row when Managed does not list it.
  const legacy = localMenuModels(cli, keys, null, SONNET);
  assert.deepEqual(values(legacy), ["claude-code/opus", SONNET]);
  assert.equal(ownKeyName(legacy[1]), "OpenRouter");
  assert.deepEqual(menuPickState(SONNET, legacy, "local"), { unlisted: false, stale: false });
  // It still runs on the key: the request sends the keyed id.
  assert.equal(localRequestModel(SONNET, legacy), `openrouter::${SONNET}`);
  assert.equal(localRequestModel("claude-code/opus", legacy), "claude-code/opus");
  assert.equal(localRequestModel("gone/model", legacy), "claude-code/opus");
  assert.equal(localRequestModel(null, []), null);
  // Managed lists it, so the plain pick runs managed and the key row keeps its keyed id.
  assert.deepEqual(values(localMenuModels(cli, keys, hosted, SONNET)), values(rows));
});

test("the @ menu lists every local row with its source, under the id a request sends", () => {
  const cli = hostCliCatalog([
    { value: "claude-code/claude-opus-5-5", label: "Opus 5.5", provider: "anthropic", reasoning_efforts: [] },
    { value: "copilot/claude-opus-5-5", label: "Opus 5.5", provider: "anthropic", reasoning_efforts: [] },
  ]);
  const managed = { value: "vendor/one", label: "One", provider: "vendor", available: true };
  const key = { value: "openrouter::vendor/one", label: "One", provider: "vendor", byok_provider: "openrouter", available: true };
  const off = { value: "vendor/off", label: "Off", provider: "vendor", available: false };
  const rows = [...cli, key, managed, off] as Parameters<typeof modelMentions>[0];
  assert.deepEqual(modelMentions(rows, null, false, "Credits"), [
    { value: "claude-code/claude-opus-5-5", name: "Opus 5.5", source: "Claude Code", label: "Opus 5.5 · Claude Code" },
    { value: "copilot/claude-opus-5-5", name: "Opus 5.5", source: "GitHub Copilot", label: "Opus 5.5 · GitHub Copilot" },
    { value: "openrouter::vendor/one", name: "One", source: "OpenRouter", label: "One · OpenRouter" },
    { value: "vendor/one", name: "One", source: "Credits", label: "One · Credits" },
  ]);
});

test("the @ menu has no Antigravity model until Antigravity listed its own", () => {
  const row = (value: string) => ({ value, label: value, provider: "antigravity", reasoning_efforts: [] });
  const offered = (values: string[], pick: string | null = null) =>
    modelMentions(localMenuModels(hostCliCatalog(values.map(row)), [], [], pick), pick, false, "Credits").map(
      (m) => m.value,
    );
  assert.deepEqual(offered(["antigravity/default"]), []);
  // The saved pick's row is not an answer of Antigravity.
  assert.deepEqual(offered(["antigravity/default"], "antigravity/pro"), []);
  assert.deepEqual(offered(["antigravity/default", "antigravity/pro"]), ["antigravity/default", "antigravity/pro"]);
});

test("the @ menu leaves out a signed-out CLI and its models", () => {
  const rows = hostCliCatalog([
    { value: "claude-code/claude-opus-5-5", label: "Opus 5.5", provider: "claude-code", reasoning_efforts: [] },
    { value: "codex-cli/gpt-6", label: "GPT-6", provider: "codex-cli", reasoning_efforts: [] },
  ]);
  const out = [
    { provider: "claude-code", provider_label: "Work Claude" },
    { provider: "opencode", provider_label: "OpenCode" },
  ];
  assert.deepEqual(
    modelMentions(rows, null, false, "Credits", out).map((m) => m.value),
    ["codex-cli/gpt-6"],
  );
  assert.deepEqual(modelMentions([], null, true, "Credits", out), []);
});

test("the @ menu of a chat on the server lists credit rows only, and none for a chat on a key", () => {
  const managed = { value: "vendor/one", label: "One", provider: "vendor", available: true };
  const key = { value: "vendor/two", label: "Two", provider: "vendor", byok_provider: "vendor", available: true };
  const rows = [managed, key] as Parameters<typeof modelMentions>[0];
  assert.deepEqual(
    modelMentions(rows, "vendor/one", true, "Credits").map((m) => [m.value, m.source]),
    [["vendor/one", ""]],
  );
  assert.deepEqual(modelMentions(rows, "vendor/two", true, "Credits"), []);
});

test("a CLI row with a service tier lists its options and has no Fast toggle", () => {
  const row = { value: "codex-cli/a", label: "A", provider: "codex-cli", reasoning_efforts: [], capabilities: ["fast_mode"] };
  const choices = [{ id: "default", label: "Standard", description: "" }];
  const tier = { id: "service_tier", label: "Speed", description: "", type: "select" as const, choices, default: null };
  const [withTier, without] = hostCliCatalog([{ ...row, options: [tier] }, { ...row, value: "codex-cli/b", options: [] }]);
  assert.deepEqual([withTier!.supports_fast, withTier!.options], [false, [tier]]);
  assert.deepEqual([without!.supports_fast, without!.options], [true, undefined]);
});

test("the @ menu gives a CLI or a key no guessed default, and only levels that a request accepts", () => {
  const levels = ["low", "medium", "high", "xhigh", "max", "ultra", "persistent", "unknown"];
  const cli = hostCliCatalog([
    { value: "codex-cli/gpt-6", label: "GPT-6", provider: "codex-cli", reasoning_efforts: levels },
  ]);
  const key = { value: "openrouter::v/one", label: "One", provider: "v", byok_provider: "openrouter", available: true, supports_thinking: true, reasoning_efforts: ["low", "high"] };
  const known = { ...key, value: "openrouter::v/two", reasoning_default_enabled: true, default_reasoning_effort: "high" };
  const rows = [...cli, key, known] as Parameters<typeof modelMentions>[0];
  assert.deepEqual(
    modelMentions(rows, null, false, "Credits").map((m) => [m.efforts, m.defaultEffort]),
    [
      [["low", "medium", "high", "xhigh", "max", "ultra", "persistent"], null],
      [["low", "high"], null],
      [["low", "high"], "high"],
    ],
  );
});

test("the @ menu gives a model the effort levels and default of the model picker, and none without levels", () => {
  const row = (value: string, extra: object) => ({ value, label: value, provider: "v", available: true, ...extra });
  const rows = [
    row("v/on", {
      supports_thinking: true,
      reasoning_efforts: ["none", "low", "medium", "high"],
      reasoning_default_enabled: true,
      default_reasoning_effort: "medium",
    }),
    row("v/opt", { supports_thinking: true, reasoning_efforts: ["low", "high"] }),
    row("v/plain", { supports_thinking: false, reasoning_efforts: ["low", "high"] }),
    row("v/off", { supports_thinking: true, reasoning_efforts: ["none"] }),
  ] as Parameters<typeof modelMentions>[0];
  assert.deepEqual(
    modelMentions(rows, null, true, "Credits").map((m) => [m.value, m.efforts, m.defaultEffort]),
    [
      ["v/on", ["low", "medium", "high"], "medium"],
      ["v/opt", ["low", "high"], "low"],
      ["v/plain", undefined, undefined],
      ["v/off", undefined, undefined],
    ],
  );
});
