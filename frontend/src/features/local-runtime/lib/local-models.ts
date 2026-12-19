/**
 * Pure helpers for the Mac app's chat model menu and the local usage labels.
 * Both chat sides list models from the linked web account: the Web side its
 * whole catalog, the Local side its OpenRouter rows, which the Mac's own
 * backend runs. When the Mac's own `claude` CLI is signed in, the Local side
 * lists its models instead (SKY-1286). The Local side also lists the models of
 * the custom endpoints saved on this Mac.
 */
import {
  SUBSCRIPTION_CLIS,
  type SubscriptionCli,
  subscriptionFromPick,
  subscriptionPick,
} from "@/shared/lib/cli-providers";
import { effortsFor, supportsEffortSlider } from "@/shared/lib/model-efforts";
import type {
  BlackboxHarness,
  BlackboxProposer,
  CatalogModel,
  ModelCatalogResponse,
} from "@/shared/types/api";
import type { RunUsageRow } from "@/shared/types/run-usage";

/**
 * The effort an agent request sends with `sent`, the model it resolved for the
 * saved `pick`. When the menu hides or drops the pick, the request runs
 * another model: the effort goes along only when `sent` takes it, as the chip
 * shows. Every other request sends the effort as is.
 */
export function replacedPickEffort(
  effort: string | null,
  pick: string | null,
  sent: string | null,
  rows: CatalogModel[] | null,
): string | null {
  if (!effort || !pick || pick === RETIRED_AUTO_MODEL || pick === sent) return effort;
  const row = sent ? rows?.find((model) => model.value === sent) : undefined;
  return row?.supports_thinking && effortsFor(sent, rows).includes(effort) ? effort : null;
}

/** The longest wait between retries of a failed catalog load. */
export const KEY_RETRY_MAX_MS = 30_000;

/** The wait before retry number `attempt` (from 0) of a failed catalog load. */
export function keyRetryDelayMs(attempt: number): number {
  return Math.min(2_000 * 2 ** attempt, KEY_RETRY_MAX_MS);
}

// Caps a side's list when the catalog flags no featured models, as the
// web app's menu does.
const WEB_MENU_CAP = 50;

/**
 * A composer menu's rows on a linked Mac: the web account's catalog (Skynet
 * credits and the account's own keys). `models` is the shortlist with the
 * default model first; `allModels` is every row the composer can list, for
 * search. A `pick` the shortlist leaves out gets its row too, so the menu
 * never judges a listed pick stale. `openRouterOnly` keeps only OpenRouter
 * rows, for a turn the Mac's own backend runs through the linked account.
 */
export function webMenuModels(
  catalog: CatalogModel[] | null | undefined,
  pick: string | null,
  openRouterOnly = false,
): { models: CatalogModel[]; allModels: CatalogModel[] } {
  // The composer drops rows it does not list, so the shortlist does too:
  // otherwise the request could send a row the chip never names.
  const allModels = (catalog ?? []).filter(
    (row) =>
      row.available &&
      menuListable(row) &&
      (!openRouterOnly || isOpenRouterModelId(row.value) || isHostCliModelId(row.value)),
  );
  const featured = allModels.filter((row) => row.featured || row.is_default);
  const rows = featured.length ? featured : allModels.slice(0, WEB_MENU_CAP);
  const kept =
    pick && !rows.some((row) => row.value === pick)
      ? allModels.find((row) => row.value === pick)
      : undefined;
  const models = [...rows, ...(kept ? [kept] : [])].sort(
    (a, b) => Number(!!b.is_default) - Number(!!a.is_default),
  );
  return { models, allModels };
}

/**
 * The model id a request sends, matching what the composer chip shows: the
 * pick when the catalog lists it, else the menu's first row. With no catalog
 * yet it sends null, and the backend runs its default model.
 */
export function webAgentModel(
  pick: string | null,
  catalog: CatalogModel[] | null | undefined,
  openRouterOnly = false,
): string | null {
  const { models, allModels } = webMenuModels(catalog, pick, openRouterOnly);
  if (pick && allModels.some((row) => row.value === pick)) return pick;
  return models[0]?.value ?? null;
}

/**
 * The model a Local-side request sends when no CLI or hosted row resolves: the
 * first custom-endpoint row, which the chip names when no pick applies here.
 */
export function customFallbackModel(
  pick: string | null,
  custom: CatalogModel[] | null,
): string | null {
  return pick && !otherSidePick(pick, "local") ? null : (custom?.[0]?.value ?? null);
}

// The Mac's own agent CLIs that the local backend can chat through
// (SKY-1293): a model id is `<provider id>/<model>`. Brand names stay as is.
// The backend also lists each public ACP registry agent as `acp:<id>`; those
// are not known ahead, so their label comes from the backend's row.
export const HOST_CLI_PROVIDERS: Readonly<Record<string, string>> = {
  "claude-code": "Claude Code",
  "codex-cli": "Codex",
  antigravity: "Antigravity",
  "gemini-cli": "Gemini CLI",
  kiro: "Kiro",
  copilot: "GitHub Copilot",
  opencode: "OpenCode",
  pi: "Pi",
  muse: "Muse",
  fx: "fx",
};

/** The host CLI provider id of a `<provider id>/<model>` id, else null. */
export function hostCliProvider(model: string | null | undefined): string | null {
  const slash = model?.indexOf("/") ?? -1;
  if (!model || slash < 1 || slash === model.length - 1) return null;
  const id = model.slice(0, slash);
  return Object.hasOwn(HOST_CLI_PROVIDERS, id) || /^acp:./.test(id) ? id : null;
}

/** Whether `model` is a `<provider id>/<model>` id that one of the Mac's own CLIs runs. */
export function isHostCliModelId(model: string | null | undefined): boolean {
  return hostCliProvider(model) !== null;
}

/**
 * Whether the composer menu lists a row: one that takes the effort slider, a
 * local CLI's, whose CLI may take no effort level, or a custom endpoint's row
 * from customEndpointCatalog, which takes one only when its endpoint declares
 * thinking.
 */
export function menuListable(row: CatalogModel): boolean {
  return supportsEffortSlider(row) || isHostCliModelId(row.value) || customEndpointRows.has(row);
}

// The rows customEndpointCatalog made. Only these custom-endpoint rows skip
// the effort rule, so the web account's own custom rows stay as they are.
const customEndpointRows = new WeakSet<CatalogModel>();

/** Whether a row is a custom endpoint's: the backend keys its id as `<provider>::<model>`. */
function isKeyedCustomRow(model: CatalogModel): boolean {
  return !!model.byok_provider && model.value.startsWith(`${model.byok_provider}::`);
}

/**
 * The Mac's own custom-endpoint models (for example an OpenAI-compatible
 * endpoint) as Local-side menu rows, from the local `/billing/byok/models`
 * list. Only a custom endpoint's row has an id that starts with its key's
 * provider and "::": a built-in provider (Anthropic, OpenAI, OpenRouter)
 * also has a base URL, but its rows keep their plain ids. The local backend
 * runs these rows on the saved key. Two endpoints can list one model, so a
 * repeated label names its provider.
 */
export function customEndpointCatalog(
  catalog: ModelCatalogResponse | null | undefined,
): CatalogModel[] {
  const names = new Map(
    (catalog?.providers ?? []).map((provider) => [provider.slug, provider.label]),
  );
  const rows = (catalog?.models ?? []).filter(
    (model) => model.available && isKeyedCustomRow(model),
  );
  const counts = new Map<string, number>();
  for (const row of rows) counts.set(row.label, (counts.get(row.label) ?? 0) + 1);
  return rows.map((model) => {
    const name = names.get(model.byok_provider ?? model.provider);
    const label =
      (counts.get(model.label) ?? 0) > 1 && name ? `${model.label} · ${name}` : model.label;
    // Thinking shows only when the endpoint declared it; the backend then
    // sends the levels. With no declaration the row takes no effort.
    const thinks = !!model.supports_thinking && !!model.reasoning_efforts?.length;
    const row = {
      ...model,
      supports_thinking: thinks,
      reasoning_efforts: thinks ? model.reasoning_efforts : [],
      label,
      display_name: label,
      featured: true,
      is_default: false,
    };
    customEndpointRows.add(row);
    return row;
  });
}

/**
 * A Local-side menu with the custom-endpoint rows added after its own rows.
 * A row the menu already lists keeps its place.
 */
export function withCustomEndpointRows(
  menu: { models: CatalogModel[]; allModels: CatalogModel[] },
  custom: CatalogModel[] | null | undefined,
): { models: CatalogModel[]; allModels: CatalogModel[] } {
  const added = (custom ?? []).filter(
    (row) => !menu.allModels.some((model) => model.value === row.value),
  );
  if (!added.length) return menu;
  return { models: [...menu.models, ...added], allModels: [...menu.allModels, ...added] };
}

/** One row of the local backend's `/local/host-cli/models` list. */
export interface HostCliModel {
  value: string;
  label: string;
  provider: string;
  /** The CLI's own name; absent from an older backend. */
  provider_label?: string;
  reasoning_efforts: string[];
  /** What the model's CLI can do in a chat turn (`plan_mode`, `steer`, `rollback` ...); absent from an older backend. */
  capabilities?: string[];
}

/**
 * The capabilities of each host CLI model that declares them. A model with no
 * list is absent, so its controls keep their old behavior.
 */
export function hostCliCapabilityMap(rows: HostCliModel[]): Map<string, ReadonlySet<string>> {
  return new Map(
    rows.flatMap((row) => (Array.isArray(row.capabilities) ? [[row.value, new Set(row.capabilities)]] : [])),
  );
}

/**
 * The host CLIs' models as menu rows, all in the shortlist; the first is the
 * side's default. Two CLIs can offer one model, so a repeated label names its CLI.
 */
export function hostCliCatalog(rows: HostCliModel[]): CatalogModel[] {
  const counts = new Map<string, number>();
  for (const row of rows) counts.set(row.label, (counts.get(row.label) ?? 0) + 1);
  return rows.map((row, index) => {
    const cli = row.provider_label || HOST_CLI_PROVIDERS[hostCliProvider(row.value) ?? ""];
    const label = (counts.get(row.label) ?? 0) > 1 && cli ? `${row.label} · ${cli}` : row.label;
    const caps = Array.isArray(row.capabilities) ? row.capabilities : null;
    // A CLI that declares its capabilities but not `effort` takes no effort level.
    const efforts = caps && !caps.includes("effort") ? [] : row.reasoning_efforts;
    return {
      value: row.value,
      label,
      display_name: label,
      provider: row.provider,
      supports_thinking: efforts.length > 0,
      reasoning_efforts: efforts,
      ...(caps ? { supports_fast: caps.includes("fast_mode") } : {}),
      supports_vision: false,
      available: true,
      featured: true,
      is_default: index === 0,
    };
  });
}

/** Whether `model` is an `openrouter/<vendor>/<model>` id. */
export function isOpenRouterModelId(model: string | null | undefined): boolean {
  return !!model && /^openrouter\/[^/]+\/[^/]/.test(model);
}

// The retired "Auto · Intelligent" entry; saved prefs and conversations may
// still carry it. The composer menu and the local request both read it as no pick.
export const RETIRED_AUTO_MODEL = "auto:intelligent";

/**
 * The 422 code the local backend returns for a turn with a model it cannot
 * run: it has no managed models, so it refuses instead of falling back.
 */
export const LOCAL_MODEL_REFUSED_CODE = "models.managed_unavailable_local";

/** Whether an error code is the local backend's no-model refusal. */
export function isLocalModelRefusal(code: string | null | undefined): boolean {
  return code === LOCAL_MODEL_REFUSED_CODE;
}

/**
 * The label of the run detail estimate row, or null to hide the row. The stored
 * estimate forecasts a Skynet model charge. BYOK and local runs do not pay it.
 */
export function runEstimateLabelKey(
  tokenSource: string | null,
  localMode: boolean,
): "submit.summary.estimate_cost" | null {
  if (localMode || tokenSource === "byok") return null;
  return "submit.summary.estimate_cost";
}

/**
 * The usage tab column that sits next to the provider column. The hosted label
 * names a Skynet charge; the local build only draws on its free local balance.
 */
export function usageChargedKey(
  localMode: boolean,
): "usage_tab.charged" | "usage_tab.charged_local" {
  return localMode ? "usage_tab.charged_local" : "usage_tab.charged";
}

type UsageNoteRow = Pick<
  RunUsageRow,
  "billing" | "charged_cents" | "provider_cents" | "api_rate_cents" | "calls" | "unpriced_calls"
>;

/**
 * The note above the local usage table, or null for none. Own-key amounts in
 * the provider column are at API rates and the provider bills the user's key,
 * so that column gets an asterisk and this note. A run whose model calls drew
 * no charge and no provider spend ran on the subscription, so nothing was
 * billed. That claim is final, so it waits until the run stops and its ledger
 * settles, and it applies only to the whole-run view. When the backend priced
 * every call's tokens at API rates, the note also explains the "*" amounts; a
 * run with an unpriced model keeps the plain note, so no partial sum reads as
 * the run's amount. Any other run, and hosted mode, gets no note.
 */
export function usageCostNoteKey(
  localMode: boolean,
  rows: readonly UsageNoteRow[],
  view: { final: boolean },
):
  | "usage_tab.api_rates_note_local"
  | "usage_tab.subscription_note_local"
  | "usage_tab.subscription_api_rates_note_local"
  | null {
  if (!localMode) return null;
  if (rows.some((r) => r.provider_cents != null)) return "usage_tab.api_rates_note_local";
  if (!view.final) return null;
  // Local mode refuses managed models (models.managed_unavailable_local), so a
  // local row with no charge and no own-key billing is a CLI call on the
  // user's subscription.
  const billed = rows.some(
    (r) =>
      r.charged_cents > 0 || r.unpriced_calls > 0 || r.billing === "byok" || r.billing === "direct",
  );
  const calls = rows.reduce((n, r) => n + r.calls, 0);
  if (calls === 0 || billed) return null;
  return rows.every((r) => r.calls === 0 || r.api_rate_cents != null)
    ? "usage_tab.subscription_api_rates_note_local"
    : "usage_tab.subscription_note_local";
}

/** A model picker group: Skynet credits, the user's own keys, or the user's own CLI subscriptions. */
export type MenuModelGroup = "credits" | "byok" | "subscriptions";

/** The heading of each model picker group. */
export const MENU_GROUP_LABELS = {
  credits: "agent.model_menu.group_credits",
  byok: "agent.model_menu.group_byok",
  subscriptions: "agent.model_menu.group_subscriptions",
} as const satisfies Record<MenuModelGroup, string>;

/** The harness that runs each subscription proposer; the backend pairs the two the same way. */
export const SUBSCRIPTION_HARNESSES = {
  antigravity: "antigravity_cli",
  claude: "claude_code",
  codex: "codex",
} as const satisfies Record<SubscriptionCli, BlackboxHarness>;

// The picker row of each subscription. A row names the CLI; the CLI model
// menu below it picks the model (SKY-1190).
const SUBSCRIPTION_ROWS = {
  antigravity: { label: "Antigravity", provider: "google" },
  claude: { label: "Claude Code", provider: "anthropic" },
  codex: { label: "Codex", provider: "openai" },
} as const satisfies Record<SubscriptionCli, { label: string; provider: string }>;

/**
 * The proposer menu's rows of the signed-in subscriptions. A row's value is
 * its subscription pick, which runs the proposer on that subscription.
 */
export function subscriptionModels(signedIn: readonly SubscriptionCli[]): CatalogModel[] {
  return SUBSCRIPTION_CLIS.filter((cli) => signedIn.includes(cli)).map((cli) => ({
    value: subscriptionPick(cli),
    ...SUBSCRIPTION_ROWS[cli],
    supports_thinking: false,
    supports_vision: false,
    available: true,
  }));
}

// The harnesses that run only on a subscription. Codex also runs with a model
// route, so it is a subscription harness only while its subscription is set.
const SUBSCRIPTION_ONLY_HARNESSES: readonly BlackboxHarness[] = ["antigravity_cli", "claude_code"];

/** Whether the proposer's harness came from a subscription pick. */
function subscriptionHarness(proposer: BlackboxProposer): boolean {
  const { harness, subscription_cli: cli } = proposer;
  if (!harness) return false;
  return (
    SUBSCRIPTION_ONLY_HARNESSES.includes(harness) ||
    (!!cli && harness === SUBSCRIPTION_HARNESSES[cli])
  );
}

/**
 * The proposer after a subscription menu pick. A subscription item runs the
 * proposer on that subscription in a box, with the CLI's own harness. Any
 * other item drops a subscription and its harness.
 */
export function subscriptionProposer(proposer: BlackboxProposer, value: string): BlackboxProposer {
  const cli = subscriptionFromPick(value);
  // A model belongs to one CLI, and the server refuses a model with no subscription.
  const model = cli && cli === proposer.subscription_cli ? proposer.subscription_model : undefined;
  if (cli) {
    return {
      ...proposer,
      harness: SUBSCRIPTION_HARNESSES[cli],
      subscription_cli: cli,
      subscription_model: model,
    };
  }
  return {
    ...proposer,
    subscription_cli: undefined,
    subscription_model: undefined,
    ...(subscriptionHarness(proposer) && { harness: undefined }),
  };
}

/** The CLI model menu item that runs the CLI's own default model. */
export const CLI_MODEL_DEFAULT = "cli-default";

/** One row of a CLI's model list, from `GET /local/cli-usage/{cli}/models`. */
export type CliModel = { id: string; label: string };

/** The proposer after a CLI model menu pick (SKY-1190). The default item sends no model. */
export function cliModelProposer(proposer: BlackboxProposer, value: string): BlackboxProposer {
  return { ...proposer, subscription_model: value === CLI_MODEL_DEFAULT ? undefined : value };
}

/**
 * The CLI model menu's rows. A saved model that the CLI no longer lists stays
 * listed, so the menu still shows it; the CLI refuses it at run time.
 */
export function cliModelOptions(
  models: readonly CliModel[],
  saved: string | null | undefined,
): CliModel[] {
  if (!saved || models.some((model) => model.id === saved)) return [...models];
  return [...models, { id: saved, label: saved }];
}

/** The model picker group a listed model belongs to. */
export function menuModelGroup(model: CatalogModel): MenuModelGroup {
  return model.byok_provider ? "byok" : "credits";
}

/** Which side of the Mac app's Local/Web pick a composer menu lists. */
export type MenuSide = "local" | "web";

/**
 * Whether a saved pick belongs to the other side: a host CLI model in
 * the Web menu, or any other non-OpenRouter model in the Local menu. Both
 * sides share one saved pick, so the menu hides such a pick but keeps it for
 * when the user switches back.
 */
export function otherSidePick(pick: string | null, side: MenuSide | undefined): boolean {
  if (!pick || !side || pick === RETIRED_AUTO_MODEL) return false;
  if (side === "web") return isHostCliModelId(pick);
  return !isOpenRouterModelId(pick) && !isHostCliModelId(pick);
}

/**
 * Whether the composer menu lists a saved pick, and whether the pick is stale
 * (the menu clears it). Only a non-empty list judges a pick, so a list that
 * still loads or failed never clears one. Custom-endpoint rows load on their
 * own, so they alone do not judge a pick. A pick from the other side is
 * unlisted but not stale, unless the list holds it (a Local-side custom
 * endpoint's row).
 */
export function menuPickState(
  pick: string | null,
  listed: CatalogModel[] | undefined,
  side: MenuSide | undefined,
): { unlisted: boolean; stale: boolean } {
  const held = !!pick && !!listed?.some((model) => model.value === pick);
  const omitted = !!pick && !!listed?.some((model) => !customEndpointRows.has(model)) && !held;
  const hidden = otherSidePick(pick, side) && !held;
  return { unlisted: omitted || hidden, stale: omitted && !hidden };
}
