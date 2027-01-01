/**
 * The models that the local chat engine lists. They replace the rows of Skynet's own reader for each CLI
 * that has them. Favorites, hidden models and the order are kept by model id, so they stay.
 */
import { engineCall, type EngineTurnInput } from "@/features/local-engine";
import { runCliLabel } from "@/shared/lib/cli-providers";
import { EFFORT_ORDER } from "@/shared/lib/model-efforts";
import { SERVICE_TIER } from "@/shared/lib/model-options";
import type { ModelOption } from "@/shared/types/api";
import { type EngineAccountInfo, engineAccountId, engineAccounts, engineReady } from "./engine-accounts";
import { ANTIGRAVITY, ANTIGRAVITY_DEFAULT, CURSOR, hostCliProvider, type HostCliModel } from "./local-models";

interface EngineOption {
  readonly id: string;
  readonly label: string;
  readonly type: "select" | "boolean";
  readonly choices: ReadonlyArray<{ readonly id: string; readonly label: string; readonly isDefault?: boolean }>;
  readonly current?: string | boolean;
  readonly role?: "reasoning" | "mode";
}

interface EngineModel {
  readonly id: string;
  readonly name: string;
  /** The service that runs the model, for a CLI with more than one. */
  readonly service?: string;
  /** The model takes a voice recording as it is. */
  readonly acceptsAudio?: boolean;
  readonly options: readonly EngineOption[];
  readonly isDefault?: boolean;
}

export interface EngineCli {
  readonly account: string;
  readonly installed: boolean;
  readonly steer: boolean | null;
  readonly planMode: boolean | null;
  readonly driver?: string;
  readonly continuation?: string | null;
  readonly models: readonly EngineModel[];
  readonly services?: ReadonlyArray<{ readonly name: string; readonly unavailable: string | null }>;
  readonly needsUpdate?: CliModelNote["needsUpdate"];
}

/** What the model list of one CLI lacks, and why. */
export interface CliModelNote {
  readonly cli: string;
  /** The names of the services that do not answer now. */
  readonly unavailable: readonly string[];
  /** The models that only a newer version of the CLI runs. */
  readonly needsUpdate: ReadonlyArray<{ readonly id: string; readonly name: string; readonly minVersion: string }>;
}

export interface EngineLists {
  readonly clis: readonly EngineCli[];
  readonly accounts: readonly EngineAccountInfo[];
}

type ModelChoice = EngineTurnInput["model"];

// Skynet knows Codex's speed by this name, which also hides its Fast toggle.
const ENGINE_TIER = "serviceTier";
const LONG_CONTEXT = "[1m]";
const ULTRACODE = "ultracode";
const EFFORT_IDS = new Set(["reasoningEffort", "effort"]);
// These come from the engine for each CLI or model.
const ENGINE_CAPABILITIES = new Set(["effort", "fast_mode", "plan_mode", "steer"]);

export const isEffort = (option: EngineOption): boolean =>
  option.type === "select" &&
  (option.role === "reasoning" || EFFORT_IDS.has(option.id)) &&
  option.choices.some(({ id }) => EFFORT_ORDER.includes(id));

// The last list, for the options of a turn.
let lastClis: readonly EngineCli[] = [];

/** Read the engine's models and sign-ins. Null when the engine cannot tell; Skynet's rows then stay. */
export async function readEngineLists(): Promise<EngineLists | null> {
  if (!(await engineReady())) return null;
  try {
    const [clis, accounts] = await Promise.all([
      engineCall<EngineCli[]>("models", "listClis"),
      engineAccounts(),
    ]);
    if (!accounts) return null;
    lastClis = clis;
    return { clis, accounts };
  } catch {
    return null;
  }
}

/** Whether the engine keeps Antigravity's sign-in and models. Skynet's own list would open another sign-in. */
export const engineHasAntigravity = (): boolean =>
  lastClis.some((cli) => cli.account === engineAccountId(ANTIGRAVITY) && cli.installed);

/**
 * Whether account `to` goes on with the CLI session of account `from`. The engine does this only for two accounts
 * that share their session files; every other account gets a new session with the text of the chat.
 */
export function accountContinues(provider: string, from: string, to: string): boolean {
  const cli = (account: string) => lastClis.find((each) => each.account === engineAccountId(provider, account));
  const [a, b] = [cli(from), cli(to)];
  return Boolean(a?.continuation && a.continuation === b?.continuation && a.driver === b.driver);
}

/** What the engine says that the list of `provider` lacks for `account`; null when nothing. */
export function engineModelNotes(provider: string, lists: EngineLists | null, account: string | null): CliModelNote | null {
  const cli = lists?.clis.find((each) => each.account === engineAccountId(provider, account));
  if (!cli?.installed) return null;
  const unavailable = (cli.services ?? []).filter((each) => each.unavailable !== null).map((each) => each.name);
  const needsUpdate = cli.needsUpdate ?? [];
  return unavailable.length || needsUpdate.length ? { cli: provider, unavailable, needsUpdate } : null;
}

function modelOption(option: EngineOption): ModelOption {
  const base = { id: option.id === ENGINE_TIER ? SERVICE_TIER : option.id, label: option.label, description: "" };
  if (option.type === "boolean")
    return { ...base, type: "boolean", default: typeof option.current === "boolean" ? option.current : null };
  return {
    ...base,
    type: "select",
    choices: option.choices.map(({ id, label }) => ({ id, label, description: "" })),
    default:
      typeof option.current === "string"
        ? option.current
        : (option.choices.find((choice) => choice.isDefault)?.id ?? null),
  };
}

export function engineRow(provider: string, cli: EngineCli, model: EngineModel, own: readonly HostCliModel[]): HostCliModel {
  const value = `${provider}/${model.id}`;
  const same = own.find((row) => row.value === value);
  const like = same ?? own[0]!;
  const effort = model.options.find(isEffort);
  const efforts = effort?.choices.map(({ id }) => id).filter((id) => EFFORT_ORDER.includes(id)) ?? [];
  return {
    ...like,
    value,
    label: same?.label ?? model.name,
    service: model.service,
    acceptsAudio: model.acceptsAudio,
    reasoning_efforts: efforts,
    // An older backend gives none, and the controls then keep their old behavior.
    capabilities: like.capabilities && [
      ...like.capabilities.filter((name) => !ENGINE_CAPABILITIES.has(name)),
      ...(efforts.length ? ["effort"] : []),
      ...(cli.planMode === true ? ["plan_mode"] : []),
      ...(cli.steer === true ? ["steer"] : []),
    ],
    // A mode has its own control in the composer.
    options: model.options.filter((option) => option !== effort && option.role !== "mode").map(modelOption),
  };
}

/**
 * Put the engine's models in the place of Skynet's `rows`. Skynet's rows say which CLIs show.
 * `accountOf` gives the account that the list is for.
 */
export function withEngineModels(
  rows: readonly HostCliModel[],
  lists: EngineLists | null,
  accountOf: (provider: string) => string | null,
): HostCliModel[] {
  const done = new Set<string>();
  const listed = rows.flatMap((row) => {
    const provider = hostCliProvider(row.value);
    const cli = provider && lists?.clis.find((each) => each.account === engineAccountId(provider, accountOf(provider)));
    if (!cli || !cli.installed || !cli.models.length) return [row];
    if (done.has(provider)) return [];
    done.add(provider);
    const own = rows.filter((each) => hostCliProvider(each.value) === provider);
    // The first row of a CLI is its default.
    const models = [...cli.models].sort((a, b) => Number(b.isDefault === true) - Number(a.isDefault === true));
    return [
      // A chat can have this pick from before the first list; the turn then takes the CLI's default.
      ...own.filter((each) => each.value === ANTIGRAVITY_DEFAULT),
      ...models.map((model) => engineRow(provider, cli, model, own)),
    ];
  });
  return [...listed, ...cursorRows(lists)];
}

/** Cursor has no CLI that Skynet reads, so its rows come from the engine alone, and only when a chat can run. */
function cursorRows(lists: EngineLists | null): HostCliModel[] {
  const account = lists?.accounts.find((each) => each.account === CURSOR);
  const cli = lists?.clis.find((each) => each.account === CURSOR);
  if (!cli?.installed || account?.signIn !== "signed_in" || account.cursor?.sdkMissing !== false) return [];
  const label = runCliLabel(CURSOR);
  const like = { value: CURSOR, label, provider: CURSOR, provider_label: label, reasoning_efforts: [], capabilities: [] };
  return [...cli.models]
    .sort((a, b) => Number(b.isDefault === true) - Number(a.isDefault === true))
    .map((model) => engineRow(CURSOR, cli, model, [like]));
}

/**
 * The engine's model choice for a turn. `model` is Skynet's id (`<provider>/<model>`), and `options` are
 * the picks of `turnModelOptions`. An effort or option that the model does not have stays out. The engine has
 * the 1M context as an option and not in the model's id, and Ultracode as a switch and not as an effort, so an
 * older pick of these becomes the option.
 */
export async function engineModelChoice(
  model: string,
  { account = null, effort = null, options = {} }: {
    account?: string | null;
    effort?: string | null;
    options?: Readonly<Record<string, string | boolean>>;
  } = {},
): Promise<ModelChoice> {
  const provider = hostCliProvider(model);
  if (!provider) throw new Error(`${model} is not a model of a local CLI`);
  const engineAccount = engineAccountId(provider, account);
  const picked = model.slice(provider.length + 1);
  const listed = () => lastClis.find((cli) => cli.account === engineAccount)?.models ?? [];
  if (!listed().length) await readEngineLists();
  const models = listed();
  let found =
    models.find((each) => each.id === picked) ??
    (model === ANTIGRAVITY_DEFAULT ? (models.find((each) => each.isDefault) ?? models[0]) : undefined);
  const picks: Record<string, string | boolean> = { ...options };
  let level = effort;
  if (!found && picked.endsWith(LONG_CONTEXT)) {
    found = models.find((each) => each.id === picked.slice(0, -LONG_CONTEXT.length));
    // The menu's own choice is newer than the suffix.
    picks.contextWindow ??= "1m";
  }
  if (effort === ULTRACODE && found?.options.some(({ id, type }) => id === ULTRACODE && type === "boolean")) {
    level = "xhigh";
    picks[ULTRACODE] = true;
  }
  const chosen: Record<string, string | boolean> = {};
  for (const option of found?.options ?? []) {
    const value = isEffort(option) ? level : picks[option.id === ENGINE_TIER ? SERVICE_TIER : option.id];
    const known =
      option.type === "boolean" ? typeof value === "boolean" : option.choices.some((choice) => choice.id === value);
    if (known) chosen[option.id] = value as string | boolean;
  }
  return {
    account: engineAccount,
    model: found?.id ?? picked,
    ...(Object.keys(chosen).length ? { options: chosen } : {}),
  };
}
