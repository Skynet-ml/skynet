/**
 * The models that the local chat engine lists. They replace the rows of Skynet's own reader for each CLI
 * that has them. Favorites, hidden models and the order are kept by model id, so they stay.
 */
import { engineCall, type EngineTurnInput } from "@/features/local-engine";
import { EFFORT_ORDER } from "@/shared/lib/model-efforts";
import { SERVICE_TIER } from "@/shared/lib/model-options";
import type { ModelOption } from "@/shared/types/api";
import { type EngineAccountInfo, engineAccountId, engineReady } from "./engine-accounts";
import { ANTIGRAVITY, ANTIGRAVITY_DEFAULT, hostCliProvider, type HostCliModel } from "./local-models";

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
  readonly options: readonly EngineOption[];
  readonly isDefault?: boolean;
}

export interface EngineCli {
  readonly account: string;
  readonly installed: boolean;
  readonly steer: boolean | null;
  readonly planMode: boolean | null;
  readonly models: readonly EngineModel[];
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
      engineCall<EngineAccountInfo[]>("providers", "list"),
    ]);
    lastClis = clis;
    return { clis, accounts };
  } catch {
    return null;
  }
}

/** Whether the engine keeps Antigravity's sign-in and models. Skynet's own list would open another sign-in. */
export const engineHasAntigravity = (): boolean =>
  lastClis.some((cli) => cli.account === engineAccountId(ANTIGRAVITY) && cli.installed);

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
  return rows.flatMap((row) => {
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
