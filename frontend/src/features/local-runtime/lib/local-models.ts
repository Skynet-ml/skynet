/**
 * Pure helpers for the Mac app's chat model menu and the local usage labels.
 * The Web side lists the linked web account's whole catalog. The Local side
 * lists three sources (SKY-1361): the Mac's own signed-in CLIs (SKY-1286),
 * the keys saved on this Mac (the OpenRouter key and custom endpoints), and
 * Managed, the web account's OpenRouter rows that run on Skynet credits.
 */
import {
  HOST_CLI_PROVIDERS,
  hostCliProvider,
  isHostCliModelId,
  SUBSCRIPTION_CLIS,
  type SubscriptionCli,
  subscriptionFromPick,
  subscriptionPick,
} from "@/shared/lib/cli-providers";
import { CHAT_MODES, type ChatMode } from "@/shared/lib/chat-mode";
import { hasServiceTier } from "@/shared/lib/model-options";
import { EFFORT_ORDER, effortsFor, supportsEffortSlider, unpickedEffort } from "@/shared/lib/model-efforts";
import { modelLabName } from "@/shared/lib/model-provider";
import type {
  BlackboxHarness,
  BlackboxProposer,
  CatalogModel,
  ModelCatalogResponse,
  ModelOption,
} from "@/shared/types/api";
import type { RunUsageRow } from "@/shared/types/run-usage";
import type { ModelMention } from "@/shared/ui/agent/file-mentions";

export { hostCliProvider, isHostCliModelId };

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

export const ANTIGRAVITY = "antigravity";
// The one Antigravity row until the user picks Antigravity: its real list can open a browser sign-in.
export const ANTIGRAVITY_DEFAULT = "antigravity/default";
// The engine alone lists its models: the backend's own reader does not know it.
export const CURSOR = "cursor";

/** Sort `rows` by CLI as the backend lists them; the ACP registry agents stay last, in their own order. */
export function inCliOrder<T extends { value: string }>(rows: readonly T[]): T[] {
  const ids = Object.keys(HOST_CLI_PROVIDERS);
  const place = (row: T) => {
    const index = ids.indexOf(hostCliProvider(row.value) ?? "");
    return index < 0 ? ids.length : index;
  };
  return [...rows].sort((a, b) => place(a) - place(b));
}

// The rows customEndpointCatalog made.
const customEndpointRows = new WeakSet<CatalogModel>();

// The rows of a saved Antigravity pick whose model Antigravity did not list yet.
const unlistedPickRows = new WeakSet<CatalogModel>();

// The name of the saved key behind each row the two key catalogs made.
const keyNames = new WeakMap<CatalogModel, string>();

/**
 * The name of the saved key a BYOK row runs on, for its menu header
 * (SKY-1361): a custom endpoint's own name, else its provider's name.
 */
export function ownKeyName(row: CatalogModel): string {
  const slug = row.byok_provider ?? row.provider;
  // modelLabName names model labs, and OpenRouter is no lab.
  return keyNames.get(row) ?? (slug === OPENROUTER_KEY ? "OpenRouter" : modelLabName(slug));
}

// The logo of a key's group whose slug is not a brand.
const keyLogos = new WeakMap<CatalogModel, string>();

/** The logo slug for the menu header of a BYOK row. */
export function ownKeyLogo(row: CatalogModel): string {
  return keyLogos.get(row) ?? row.byok_provider ?? row.provider;
}

/** Gives a BYOK row that comes from outside the key catalogs the name and the logo of its group. */
export function nameOwnKeyRow(row: CatalogModel, name: string, logo: string): CatalogModel {
  keyNames.set(row, name);
  keyLogos.set(row, logo);
  return row;
}

// The CLI's own name behind each row hostCliCatalog made; a registry agent has no other source for it.
const cliNames = new WeakMap<CatalogModel, string>();

// The OpenRouter key's rows that openRouterKeyCatalog made. Like the custom-endpoint
// rows they load on their own, so they alone never judge a saved pick.
const openRouterKeyRows = new WeakSet<CatalogModel>();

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
    if (name) keyNames.set(row, name);
    return row;
  });
}

const OPENROUTER_KEY = "openrouter";

/**
 * The models of the OpenRouter key saved on this Mac, from the local
 * `/billing/byok/models` list. Managed lists the same OpenRouter ids, so each
 * row gets the keyed id `openrouter::<id>`: the backend runs a keyed pick on
 * the key and a plain one on Skynet credits (SKY-1361).
 */
export function openRouterKeyCatalog(
  catalog: ModelCatalogResponse | null | undefined,
): CatalogModel[] {
  const name =
    catalog?.providers?.find((provider) => provider.slug === OPENROUTER_KEY)?.label ?? "OpenRouter";
  return (catalog?.models ?? [])
    .filter(
      (model) =>
        model.available &&
        model.byok_provider === OPENROUTER_KEY &&
        isOpenRouterModelId(model.value),
    )
    .map((model) => {
      const row = { ...model, value: `${OPENROUTER_KEY}::${model.value}`, is_default: false };
      openRouterKeyRows.add(row);
      keyNames.set(row, name);
      return row;
    });
}

/**
 * The Local side's rows in section order: the signed-in CLIs, the keys saved
 * on this Mac, then Managed. Managed is the web account's OpenRouter rows that
 * run on Skynet credits, its suggested rows first and then the rest, each
 * once. With no linked account `hosted` is empty and Managed has no rows. The
 * first row runs with no pick.
 *
 * A plain OpenRouter `pick` saved before SKY-1361 that Managed does not list
 * names the key's row under that plain id, so the pick stays. The request
 * sends its keyed id (localRequestModel), so it runs on the key.
 *
 * A saved Antigravity `pick` keeps a row until Antigravity lists its models,
 * so the chat does not move to another CLI.
 */
export function localMenuModels(
  cli: CatalogModel[] | null | undefined,
  keys: CatalogModel[] | null | undefined,
  hosted: CatalogModel[] | null | undefined,
  pick: string | null = null,
): CatalogModel[] {
  const managed = webMenuModels(
    hosted?.filter((row) => !row.byok_provider),
    null,
    true,
  );
  const legacy =
    pick && isOpenRouterModelId(pick) && !managed.allModels.some((row) => row.value === pick)
      ? `${OPENROUTER_KEY}::${pick}`
      : null;
  const keyRows = (keys ?? []).map((row) => {
    if (row.value !== legacy || !openRouterKeyRows.has(row)) return row;
    const plain = { ...row, value: pick! };
    openRouterKeyRows.add(plain);
    keyNames.set(plain, ownKeyName(row));
    return plain;
  });
  const cliRows = (cli ?? []).flatMap((row) => {
    if (row.value !== ANTIGRAVITY_DEFAULT || !pick || hostCliProvider(pick) !== ANTIGRAVITY) return [row];
    if (antigravityListed(cli ?? [])) return [row];
    const label = pick.slice(ANTIGRAVITY.length + 1);
    const saved = { ...row, value: pick, label, display_name: label, is_default: false };
    unlistedPickRows.add(saved);
    cliNames.set(saved, cliNames.get(row) ?? HOST_CLI_PROVIDERS[ANTIGRAVITY]!);
    return [row, saved];
  });
  const rows = [...cliRows, ...keyRows, ...managed.models, ...managed.allModels];
  return rows.filter(
    (row, index) =>
      row.available && rows.findIndex((r) => r.value === row.value) === index,
  );
}

/**
 * The model id a Local agent request sends for `pick` among the menu `rows`
 * (localMenuModels): the listed pick, else the first row. A key row listed
 * under a plain id sends its keyed id, so it runs on the key the menu shows
 * and never on managed credits.
 */
export function localRequestModel(pick: string | null, rows: CatalogModel[]): string | null {
  const row = (pick ? rows.find((r) => r.value === pick) : undefined) ?? rows[0];
  if (!row) return null;
  const keyed = openRouterKeyRows.has(row) && !row.value.startsWith(`${OPENROUTER_KEY}::`);
  return keyed ? `${OPENROUTER_KEY}::${row.value}` : row.value;
}

/** One row of the local backend's `/local/host-cli/models` list. */
export interface HostCliModel {
  value: string;
  label: string;
  provider: string;
  /** The CLI's own name; absent from an older backend. */
  provider_label?: string;
  /** The service that runs the model, for a CLI with more than one. */
  service?: string;
  /** The model takes a voice recording as it is. */
  acceptsAudio?: boolean;
  reasoning_efforts: string[];
  /** What the model's CLI can do in a chat turn (`plan_mode`, `steer`, `rollback` ...); absent from an older backend. */
  capabilities?: string[];
  /** The chat modes the CLI can run, strict to free; absent from an older backend. */
  modes?: string[];
  /** The model's own options besides effort; absent from an older backend. */
  options?: ModelOption[];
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

/** The capabilities or modes of `model`'s CLI. A saved Antigravity model that is not listed yet has those of the default. */
export function ofHostCliModel<T>(byModel: ReadonlyMap<string, T>, model: string | null | undefined): T | undefined {
  if (!model) return undefined;
  const own = byModel.get(model);
  return own ?? (hostCliProvider(model) === ANTIGRAVITY ? byModel.get(ANTIGRAVITY_DEFAULT) : undefined);
}

/** Whether `rows` have models that Antigravity itself listed. */
function antigravityListed(rows: readonly CatalogModel[]): boolean {
  return rows.some(
    (row) =>
      hostCliProvider(row.value) === ANTIGRAVITY &&
      row.value !== ANTIGRAVITY_DEFAULT &&
      !unlistedPickRows.has(row),
  );
}

/** The chat modes of each host CLI model that lists them, strict to free. */
export function hostCliModeMap(rows: HostCliModel[]): Map<string, readonly ChatMode[]> {
  return new Map(
    rows.flatMap((row) => {
      const modes = CHAT_MODES.filter((mode) => row.modes?.includes(mode));
      return modes.length > 0 ? [[row.value, modes] as const] : [];
    }),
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
    const model: CatalogModel = {
      value: row.value,
      label,
      display_name: label,
      provider: row.provider,
      ...(row.service ? { service: row.service } : {}),
      ...(row.acceptsAudio ? { acceptsAudio: true } : {}),
      supports_thinking: efforts.length > 0,
      reasoning_efforts: efforts,
      ...(caps ? { supports_fast: caps.includes("fast_mode") && !hasServiceTier(row.options) } : {}),
      ...(row.options?.length ? { options: row.options } : {}),
      supports_vision: false,
      available: true,
      featured: true,
      is_default: index === 0,
    };
    if (cli) cliNames.set(model, cli);
    return model;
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

type UsageNoteRow = Pick<RunUsageRow, "charged_cents" | "api_rate_cents" | "calls">;

/**
 * The note above the local usage table, or null for none. A run whose model
 * calls drew no charge ran on the subscription, so nothing was billed. That
 * claim is final, so it waits until the run stops and its ledger settles, and
 * it applies only to the whole-run view. When the backend priced every call's
 * tokens at API rates, the note also explains the "*" amounts; a run with an
 * unpriced model keeps the plain note, so no partial sum reads as the run's
 * amount. A run where any model used the owner's key gets no note here: that
 * key paid the provider, and the table has its own note for it. Any
 * other run, and hosted mode, gets no note.
 */
export function usageCostNoteKey(
  localMode: boolean,
  rows: readonly UsageNoteRow[],
  view: { final: boolean; ownKey: boolean },
): "usage_tab.subscription_note_local" | "usage_tab.subscription_api_rates_note_local" | null {
  if (!localMode || !view.final || view.ownKey) return null;
  // A managed call on the linked account bills the web account, not this
  // Mac, so a local row with no charge is a CLI call on the user's subscription.
  const billed = rows.some((r) => r.charged_cents > 0);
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
    SUBSCRIPTION_CLIS.some((known) => known === cli && harness === SUBSCRIPTION_HARNESSES[known])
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
 * Whether a saved pick belongs to the other side: a host CLI model or a key
 * saved on this Mac (a `<provider>::<model>` id) in the Web menu, or any other
 * non-OpenRouter model in the Local menu. Both sides share one saved pick, so
 * the menu hides such a pick but keeps it for when the user switches back.
 */
export function otherSidePick(pick: string | null, side: MenuSide | undefined): boolean {
  if (!pick || !side || pick === RETIRED_AUTO_MODEL) return false;
  if (side === "web") return isHostCliModelId(pick) || pick.includes("::");
  return !isOpenRouterModelId(pick) && !isHostCliModelId(pick);
}

/**
 * Whether the composer menu lists a saved pick, and whether the pick is stale
 * (the menu clears it). Only a non-empty list judges a pick, so a list that
 * still loads or failed never clears one. Custom-endpoint and OpenRouter key
 * rows load on their own, so they alone do not judge a pick. A pick from the other side is
 * unlisted but not stale, unless the list holds it (a Local-side custom
 * endpoint's row). A host CLI pick on the Local side stays the pick even when
 * the chat's account does not have it: only the user moves a chat to another CLI.
 */
export function menuPickState(
  pick: string | null,
  listed: CatalogModel[] | undefined,
  side: MenuSide | undefined,
): { unlisted: boolean; stale: boolean } {
  if (side === "local" && isHostCliModelId(pick)) return { unlisted: false, stale: false };
  const held = !!pick && !!listed?.some((model) => model.value === pick);
  const omitted =
    !!pick &&
    !!listed?.some((model) => !customEndpointRows.has(model) && !openRouterKeyRows.has(model)) &&
    !held;
  const hidden = otherSidePick(pick, side) && !held;
  return { unlisted: omitted || hidden, stale: omitted && !hidden };
}

/** A host CLI that is installed and shown, but signed out, so none of its models can run. */
export interface SignedOutCli {
  provider: string;
  provider_label: string;
}

/**
 * The models the composer's "@" menu lists, from the model picker's rows. A
 * tagged model runs as a subagent. A turn on this Mac can run every row. For a turn on
 * the server, "@" lists only the rows on Skynet credits, and none when the chat's own
 * model runs on a key. The agent of such a chat can still pick a model of any saved key.
 *
 * Args:
 *   rows: The picker's rows (`localMenuModels`, `webMenuModels` or the catalog).
 *   pick: The chat's model.
 *   server: Whether the turn runs on the server.
 *   credits: The name of the Skynet credits group.
 *   signedOut: The signed-out host CLIs. The model picker still lists their fixed rows.
 *
 * Returns:
 *   One entry per row that can run, in the picker's order.
 *   Antigravity has none until it listed its models: a subagent must not open its sign-in.
 */
export function modelMentions(
  rows: CatalogModel[],
  pick: string | null,
  server: boolean,
  credits: string,
  signedOut: readonly SignedOutCli[] = [],
): ModelMention[] {
  const parent = rows.find((row) => row.value === pick);
  if (server && parent?.byok_provider) return [];
  const closed = server ? [] : signedOut;
  const antigravity = antigravityListed(rows);
  return rows
    .filter((row) => row.available !== false && !(server && row.byok_provider))
    .filter((row) => antigravity || hostCliProvider(row.value) !== ANTIGRAVITY)
    .filter((row) => !(cliNames.has(row) && closed.some((cli) => row.value.startsWith(`${cli.provider}/`))))
    .map((row) => {
      const cli = cliNames.get(row);
      const own = cli ?? (row.byok_provider ? ownKeyName(row) : null);
      const shown = row.display_name?.trim() || row.label;
      const name = own && shown.endsWith(` · ${own}`) ? shown.slice(0, -` · ${own}`.length) : shown;
      const efforts = supportsEffortSlider(row)
        ? effortsFor(row.value, [row]).filter(
            // An older server can list a CLI's level that no request accepts.
            (level) => level !== "none" && EFFORT_ORDER.includes(level),
          )
        : [];
      // The lowest-level rule of `unpickedEffort` is for credits. A CLI or a key with no known
      // default gets no level, and then runs at its own.
      const ownDefault = (cliNames.has(row) || row.byok_provider) && !row.reasoning_default_enabled;
      return {
        value: localRequestModel(row.value, rows)!,
        name,
        source: own ?? (server ? "" : credits),
        label: own || !server ? `${name} · ${own ?? credits}` : name,
        ...(efforts.length ? { efforts, defaultEffort: ownDefault ? null : unpickedEffort(row) } : {}),
      };
    });
}
