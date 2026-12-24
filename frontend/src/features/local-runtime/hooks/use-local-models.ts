"use client";

import * as React from "react";
import { fetchWithAuthRetry, getByokModels } from "@/shared/lib/api";
import { tI18n } from "@/shared/lib/i18n";
import { msg } from "@/shared/lib/messages";
import { modelDisplayName } from "@/shared/lib/model-provider";
import {
  cachedHostedCatalog,
  getHostedModelCatalog,
  onByokModelCatalogChange,
} from "@/shared/lib/model-catalog";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { supportsEffortSlider } from "@/shared/lib/model-efforts";
import type { CatalogModel } from "@/shared/types/api";
import {
  customEndpointCatalog,
  ANTIGRAVITY,
  type HostCliModel,
  hostCliCapabilityMap,
  hostCliCatalog,
  hostCliModelCapabilities,
  hostCliProvider,
  inCliOrder,
  isHostCliModelId,
  isLocalModelRefusal,
  keyRetryDelayMs,
  localMenuModels,
  localRequestModel,
  openRouterKeyCatalog,
  replacedPickEffort,
  webAgentModel,
  webMenuModels,
  type MenuSide,
  type SignedOutCli,
} from "../lib/local-models";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import { ACCOUNT_CLIS, ACCOUNTS_CHANGED_EVENT, listAccountsOf } from "../lib/cli-accounts";
import { loadAccounts } from "./use-cli-accounts";

/** Whether the CLI rows of a chat's accounts are known, still load, or did not load. */
export type CliListState = "ready" | "loading" | "failed";

/** One CLI's part of the model list: the answer of one load, for one account. */
interface CliPart {
  load: number;
  rows: HostCliModel[];
  signedOut: SignedOutCli[];
}
/** A request that runs. `keys` names the parts that it brings. */
interface CliLoad {
  number: number;
  only?: string;
  keys: string[];
}
// Every part belongs to one CLI and account (`partKey`), so a list is only ever built from the
// parts of the accounts that ask for it, and a late answer lands under its own account.
const hostCliParts = new Map<string, CliPart>();
// The key that stands for "which CLIs this Mac has": only a load of every CLI answers it.
const EVERY_CLI = "*";
let everyCliListed = false;
const hostCliRunning = new Set<CliLoad>();
// The keys whose loads ended with a failure. An answer from before a change to the account is no failure.
const hostCliFailed = new Set<string>();
// Loads can overlap: an older answer must not replace a newer one.
let hostCliLoads = 0;
// Loads up to this number can hold an account's models from before a change to that account.
const hostCliChanged = new Map<string, number>();
// What a model's CLI can do and the model's name do not depend on the account.
let hostCliCaps: ReadonlyMap<string, ReadonlySet<string>> = new Map();
const hostCliNames = new Map<string, string>();
// The accounts of the chat on screen (`listAccountsOf`); null on the Web side and until they are known.
let shownAccounts: string | null = null;
// The last rows of the keys saved on this Mac (custom endpoints, then the
// OpenRouter key) the local backend gave, for the same reason.
let customRows: CatalogModel[] | null = null;
// Counts the saved-key changes, so a list requested before a change is not kept.
let customKeyChanges = 0;
onByokModelCatalogChange(() => {
  customRows = null;
  customKeyChanges += 1;
});
const hostCliListeners = new Set<() => void>();
const tellHostCliListeners = () => {
  for (const tell of hostCliListeners) tell();
};

const ACCOUNT_PARAMS = { "claude-code": "claude_account", "codex-cli": "codex_account" } as const;

/** The key of a CLI's part: the CLI and, for a CLI with accounts, the account that `accounts` names. */
function partKey(cli: string, accounts: string): string {
  const account = Object.hasOwn(ACCOUNT_PARAMS, cli)
    ? new URLSearchParams(accounts).get(ACCOUNT_PARAMS[cli as keyof typeof ACCOUNT_PARAMS])
    : null;
  return `${cli}@${account ?? ""}`;
}

/** The parts that the list of `accounts` still needs. */
const missingParts = (accounts: string): string[] => [
  ...(everyCliListed ? [] : [EVERY_CLI]),
  ...ACCOUNT_CLIS.map((cli) => partKey(cli, accounts)).filter((key) => !hostCliParts.has(key)),
];

/** The CLI rows of `accounts`, or null while one of their parts is not known. */
function hostCliRowsOf(accounts: string | null): CatalogModel[] | null {
  if (accounts === null || missingParts(accounts).length) return null;
  return hostCliCatalog(inCliOrder(partsOf(accounts).flatMap((part) => part.rows)));
}

/** The parts of `accounts`; the CLIs that have no accounts are in every list. */
function partsOf(accounts: string): CliPart[] {
  const own = new Set(ACCOUNT_CLIS.map((cli) => partKey(cli, accounts)));
  return [...hostCliParts].flatMap(([key, part]) =>
    own.has(key) || !Object.hasOwn(ACCOUNT_PARAMS, key.slice(0, key.lastIndexOf("@"))) ? [part] : [],
  );
}

/** Whether load `number` can hold a CLI's models from before the last change to its accounts. */
const beforeChange = (number: number, cli: string) => number <= (hostCliChanged.get(cli) ?? 0);

/** Whether `load` brings `key`. One from before a change to the CLI's accounts does not. */
const brings = (load: CliLoad, key: string) =>
  load.keys.includes(key) && !beforeChange(load.number, key.slice(0, key.lastIndexOf("@")));

/** Whether a load that runs brings `key`. */
const loadRuns = (key: string) => [...hostCliRunning].some((load) => brings(load, key));

/** Whether the list of `accounts` is known, still loads, or did not load. */
function hostCliState(accounts: string | null): CliListState {
  if (accounts === null) return "loading";
  const missing = missingParts(accounts);
  if (!missing.length) return "ready";
  return missing.some((key) => hostCliFailed.has(key)) ? "failed" : "loading";
}

/** Ask the local backend for the models of every CLI, or of `only`, and keep them under `accounts`. */
async function fetchHostCliModels(load: number, accounts: string, only?: string): Promise<void> {
  const query = new URLSearchParams(accounts);
  if (only) query.set("provider", only);
  const search = query.size ? `?${query}` : "";
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/host-cli/models${search}`, {
    method: "GET",
  });
  if (!res.ok) throw new Error(`host CLI models: ${res.status}`);
  const body = (await res.json()) as {
    models: HostCliModel[];
    signed_out?: SignedOutCli[];
    failed?: boolean;
  };
  if (body.failed) throw new Error(`host CLI models: ${only} did not list them`);
  // Its sign-in can take minutes. A list of every CLI in that time has only Antigravity's default.
  if (only === ANTIGRAVITY) load = ++hostCliLoads;
  const signedOut = body.signed_out ?? [];
  const known = [...hostCliParts.keys()].map((key) => key.slice(0, key.lastIndexOf("@")));
  const answered = [...body.models.map((row) => hostCliProvider(row.value)), ...signedOut.map((cli) => cli.provider)];
  // A list of every CLI also says which CLIs are gone.
  for (const cli of only ? [only] : new Set([...ACCOUNT_CLIS, ...known, ...answered])) {
    if (!cli) continue;
    const key = partKey(cli, accounts);
    if (load < (hostCliParts.get(key)?.load ?? 0) || beforeChange(load, cli)) continue;
    hostCliParts.set(key, {
      load,
      rows: body.models.filter((row) => hostCliProvider(row.value) === cli),
      signedOut: signedOut.filter((row) => row.provider === cli),
    });
  }
  if (!only) everyCliListed = true;
  hostCliCaps = new Map([...hostCliCaps, ...hostCliCapabilityMap(body.models)]);
  for (const row of body.models) hostCliNames.set(row.value, row.label);
}

/** Load the models of every CLI, or of `only`, for `accounts`. A failed load keeps the parts that are known. */
function loadHostCliModels(accounts: string, only?: string): void {
  const keys = only
    ? [partKey(only, accounts)]
    : [EVERY_CLI, ...ACCOUNT_CLIS.map((cli) => partKey(cli, accounts))];
  for (const key of keys) hostCliFailed.delete(key);
  const load: CliLoad = { number: ++hostCliLoads, only, keys };
  hostCliRunning.add(load);
  const end = (failed: boolean) => {
    hostCliRunning.delete(load);
    // Another load can still bring the key.
    if (failed) for (const key of keys) if (brings(load, key) && !loadRuns(key)) hostCliFailed.add(key);
    tellHostCliListeners();
  };
  void fetchHostCliModels(load.number, accounts, only).then(
    () => end(false),
    () => end(true),
  );
  tellHostCliListeners();
}

/** After a change to the accounts of `cli`, forget its models for every account that is not on screen. */
function forgetHostCliParts(cli: string): void {
  hostCliChanged.set(cli, hostCliLoads);
  const shown = shownAccounts === null ? null : partKey(cli, shownAccounts);
  for (const key of hostCliParts.keys()) if (key.startsWith(`${cli}@`) && key !== shown) hostCliParts.delete(key);
}

/**
 * The rows a turn on `accounts` resolves its pick against, after the loads that bring them. An
 * answer from before a change to the account is dropped, so the turn asks again: once for each
 * change. A failed load ends the wait, but a failure from before the turn does not.
 */
async function awaitHostCliRows(accounts: string): Promise<CatalogModel[]> {
  for (let waited = false; ; waited = true) {
    const rows = hostCliRowsOf(accounts);
    if (rows) return rows;
    const idle = missingParts(accounts).filter((key) => !loadRuns(key));
    if (idle.length) {
      if (waited && idle.some((key) => hostCliFailed.has(key))) throw new ModelNotSentError("cli_models.load_failed");
      if (idle.includes(EVERY_CLI)) loadHostCliModels(accounts);
      else for (const cli of ACCOUNT_CLIS) if (idle.includes(partKey(cli, accounts))) loadHostCliModels(accounts, cli);
    }
    await nextHostCliChange();
  }
}

/** Wait until a load starts or ends. */
const nextHostCliChange = () =>
  new Promise<void>((resolve) => {
    const tell = () => {
      hostCliListeners.delete(tell);
      resolve();
    };
    hostCliListeners.add(tell);
  });

/** Why a turn did not start: the models of the chat's accounts are not known, or do not have its model. */
export class ModelNotSentError extends Error {
  constructor(key: "cli_models.load_failed" | "cli_models.not_available", params?: { model: string }) {
    super(params ? msg(key, params) : msg(key));
  }
}

/** The refusal for a chosen CLI model that the chat's accounts do not have. */
const modelNotAvailable = (model: string) =>
  new ModelNotSentError("cli_models.not_available", {
    model: hostCliNames.get(model) ?? modelDisplayName(model),
  });

/** Whether Antigravity lists its models now, for a pick. The user may have to sign in for it. */
const antigravityLists = () => [...hostCliRunning].some((load) => load.only === ANTIGRAVITY);

/** List Antigravity's models for a user action, one list at a time. */
function listAntigravity(): void {
  if (!antigravityLists()) loadHostCliModels("", ANTIGRAVITY);
}

/** Whether the last list of Antigravity's models failed, while the menu has Antigravity. */
function antigravityFailed(): boolean {
  const key = partKey(ANTIGRAVITY, "");
  return hostCliFailed.has(key) && !!hostCliParts.get(key)?.rows.length;
}

/**
 * List a CLI again because the user picked `model`. Only Antigravity needs it: its list opens a
 * browser sign-in when nobody is signed in, so no other list starts it.
 */
export function listPickedCli(model: string | null): void {
  if (isLocalMode() && hostCliProvider(model) === ANTIGRAVITY) listAntigravity();
}

/** Stop the Antigravity list that a pick started, and its sign-in. */
async function cancelAntigravityList(): Promise<void> {
  // The list that runs then ends by itself.
  await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/host-cli/antigravity/listing`, {
    method: "DELETE",
  }).catch(() => undefined);
}

/** Load the models of the keys saved on this Mac; empty when there are none. */
async function loadCustomEndpointModels(): Promise<CatalogModel[]> {
  const changes = customKeyChanges;
  const catalog = await getByokModels("local");
  // An OpenRouter key with its own base URL is a custom endpoint too, so its
  // keyed rows can repeat; localMenuModels keeps the first.
  const rows = [...customEndpointCatalog(catalog), ...openRouterKeyCatalog(catalog)];
  if (changes !== customKeyChanges) return loadCustomEndpointModels();
  customRows = rows;
  return rows;
}

/**
 * What the host CLI behind `model` can do in a chat turn, from the last list
 * the local backend gave; null for any other model or one with no list.
 */
export function hostCliCapabilities(model: string | null | undefined): ReadonlySet<string> | null {
  return hostCliModelCapabilities(hostCliCaps, model) ?? null;
}

/**
 * The host CLI model a Local-side turn of `pick` runs in the chat on screen, as the chip shows it:
 * a CLI pick itself, else what the list of the chat's accounts resolves the pick to.
 */
export function hostCliTurnModel(pick: string | null): string | null {
  const rows = isHostCliModelId(pick) ? null : hostCliRowsOf(shownAccounts);
  return rows?.length ? localRequestModel(pick, localMenuModels(rows, null, null, pick)) : pick;
}

/**
 * The model id an agent request sends: the model the composer chip shows.
 * The Web side resolves the pick against the linked web account's catalog;
 * `openRouterOnly` keeps its OpenRouter rows. The Local side (`web` false)
 * resolves it against the rows of the accounts that `of` names: the turn's own chat
 * and picks, which need not be the chat on screen. A CLI model that those accounts do not
 * have, or whose list did not load, throws `ModelNotSentError`: the turn never moves to
 * another CLI by itself. Hosted builds send the composer's choice unchanged.
 */
export async function localAgentModel(
  model: string | null,
  web = false,
  openRouterOnly = false,
  of?: { chat: string | null; picks: Readonly<Record<string, string>> },
): Promise<string | null> {
  if (!isLocalMode()) return model;
  const catalog = await getHostedModelCatalog().catch(() => null);
  if (web) return webAgentModel(model, catalog?.models, openRouterOnly);
  const keys = customRows ?? (await loadCustomEndpointModels().catch(() => []));
  const others = localMenuModels(null, keys, catalog?.models, model);
  if (model && others.some((row) => row.value === model)) return localRequestModel(model, others);
  const accounts = of
    ? await loadAccounts(of.chat).then(
        ({ data }) => listAccountsOf(data, of.picks),
        () => null,
      )
    : "";
  if (accounts === null) throw new ModelNotSentError("cli_models.load_failed");
  const rows = localMenuModels(await awaitHostCliRows(accounts), keys, catalog?.models, model);
  if (isHostCliModelId(model) && !rows.some((row) => row.value === model)) throw modelNotAvailable(model!);
  return localRequestModel(model, rows);
}

/**
 * The effort an agent request sends with `sent`, the model localAgentModel
 * resolved for `pick`: the composer's effort, unless the menu hid or dropped
 * the pick and `sent` does not take that effort. Hosted builds send the
 * composer's effort unchanged.
 */
export function localAgentEffort(
  pick: string | null,
  effort: string | null,
  sent: string | null,
  _web = false,
): string | null {
  if (!isLocalMode()) return effort;
  // A custom model takes an effort level only when it shows the slider, so an
  // endpoint that never declared thinking gets none to refuse.
  const custom = sent ? customRows?.find((row) => row.value === sent) : undefined;
  if (custom) return supportsEffortSlider(custom) ? effort : null;
  return replacedPickEffort(effort, pick, sent, [
    ...(cachedHostedCatalog()?.models ?? []),
    ...(customRows ?? []),
  ]);
}

/**
 * The composer menu's models in the local build, for the side the turn runs
 * on. The Web side (`web`) lists the web account's catalog: Skynet credits and
 * the account's own keys. The Local side lists the signed-in host CLIs'
 * models, the models of the keys saved on this Mac, and Managed
 * (localMenuModels). `pick` is the saved model, which keeps a listed pick in
 * the Web shortlist. Hosted builds
 * get undefined and keep the catalog. `capabilities` maps each host CLI model
 * to what its CLI can do in a chat turn; only the Local side gets it, and it
 * changes when the list loads, so the gates it drives render again. `listAccounts`
 * names the chat's accounts for the list (`listAccountsOf`): empty for the default accounts, null
 * while they are not known. The CLI rows are only ever those of `listAccounts`; `cliList` says
 * whether they are known, and `reload` loads them again. `pickName` names a CLI pick meanwhile.
 * `retryAccounts` is present when the chat's accounts did not load, so its models cannot load either.
 * `signedOut` lists the signed-out host CLIs, whose models "@" leaves out.
 */
export function useLocalAgentMenuModels(
  pick: string | null,
  web: boolean,
  openRouterOnly = false,
  listAccounts: string | null = "",
  retryAccounts?: () => void,
): {
  models: CatalogModel[] | undefined;
  allModels: CatalogModel[] | undefined;
  side: MenuSide | undefined;
  capabilities?: ReadonlyMap<string, ReadonlySet<string>>;
  signedOut?: readonly SignedOutCli[];
  cliList?: CliListState;
  reload?: () => void;
  pickName?: string;
  /** Why a send with this pick would not start; null when it can, or can wait for the list. */
  refusal?: ModelNotSentError | null;
  /** Ends the Antigravity list that a pick started, on either side; absent while none runs. */
  cancelAntigravity?: () => void;
  /** Lists Antigravity's models again; present only after that list failed. */
  retryAntigravity?: () => void;
} {
  const local = isLocalMode();
  const [hostedModels, setHostedModels] = React.useState<CatalogModel[] | null>(
    () => cachedHostedCatalog()?.models ?? null,
  );
  const [hostedTries, setHostedTries] = React.useState(0);
  // Counts the changes of the CLI parts, which live outside React.
  const [cliChanges, showCliChange] = React.useReducer((n: number) => n + 1, 0);
  const [providerChanges, setProviderChanges] = React.useState(0);
  // What the last list was asked for; null after the Web side, whose return loads it again.
  const askedRef = React.useRef<{ changes: number; accounts: string } | null>(null);
  React.useEffect(() => {
    if (!local) return;
    const reload = () => {
      for (const cli of ACCOUNT_CLIS) forgetHostCliParts(cli);
      setProviderChanges((n) => n + 1);
    };
    const onAccounts = (event: Event) => {
      const cli = (event as CustomEvent<string | undefined>).detail;
      if (!cli) return reload();
      // Only a pick lists Antigravity (`listPickedCli`).
      if (cli === ANTIGRAVITY) return;
      forgetHostCliParts(cli);
      if (shownAccounts !== null) loadHostCliModels(shownAccounts, cli);
    };
    hostCliListeners.add(showCliChange);
    window.addEventListener(PROVIDERS_CHANGED_EVENT, reload);
    window.addEventListener(ACCOUNTS_CHANGED_EVENT, onAccounts);
    return () => {
      hostCliListeners.delete(showCliChange);
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, reload);
      window.removeEventListener(ACCOUNTS_CHANGED_EVENT, onAccounts);
    };
  }, [local]);
  const [customModels, setCustomModels] = React.useState<CatalogModel[] | null>(() => customRows);
  React.useEffect(() => {
    shownAccounts = local && !web ? listAccounts : null;
    if (!local || web) askedRef.current = null;
    if (shownAccounts === null) return;
    const asked = askedRef.current;
    askedRef.current = { changes: providerChanges, accounts: shownAccounts };
    // Each mount, switch to Local and provider change reloads it, so a new sign-in shows up.
    if (asked?.changes !== providerChanges || !(everyCliListed || loadRuns(EVERY_CLI))) {
      loadHostCliModels(shownAccounts);
      return;
    }
    // Another chat or account changes only the CLIs whose account differs. A change to an account
    // while no list was on screen left its part empty.
    for (const cli of ACCOUNT_CLIS) {
      const key = partKey(cli, shownAccounts);
      if (partKey(cli, asked.accounts) !== key || !(hostCliParts.has(key) || loadRuns(key)))
        loadHostCliModels(shownAccounts, cli);
    }
  }, [local, web, providerChanges, listAccounts]);
  React.useEffect(() => {
    if (!local || web) return;
    let active = true;
    // After a key change a failed load leaves no rows, so a deleted key's models go.
    const loadCustom = () =>
      void loadCustomEndpointModels()
        .catch(() => customRows)
        .then((rows) => {
          if (active) setCustomModels(rows);
        });
    loadCustom();
    const unsubscribe = onByokModelCatalogChange(loadCustom);
    return () => {
      active = false;
      unsubscribe();
    };
  }, [local, web, providerChanges]);
  React.useEffect(() => {
    if (!local) return;
    let active = true;
    let retry: ReturnType<typeof setTimeout> | undefined;
    getHostedModelCatalog()
      .then((catalog) => {
        if (active) setHostedModels(catalog.models);
      })
      .catch(() => {
        if (active)
          retry = setTimeout(() => setHostedTries((n) => n + 1), keyRetryDelayMs(hostedTries));
      });
    return () => {
      active = false;
      clearTimeout(retry);
    };
  }, [local, hostedTries]);
  return React.useMemo(() => {
    if (!local) return { models: undefined, allModels: undefined, side: undefined };
    const cancelAntigravity = antigravityLists() ? () => void cancelAntigravityList() : undefined;
    if (web) return { ...webMenuModels(hostedModels, pick, openRouterOnly), side: "web", cancelAntigravity };
    const cliList = retryAccounts ? "failed" : hostCliState(listAccounts);
    const rows = localMenuModels(hostCliRowsOf(listAccounts), customModels, hostedModels, pick);
    const own = hostCliModelCapabilities(hostCliCaps, pick);
    const listed = !!pick && rows.some((row) => row.value === pick);
    let refusal: ModelNotSentError | null = null;
    if (cliList === "failed" && !listed) refusal = new ModelNotSentError("cli_models.load_failed");
    else if (cliList === "ready" && !listed && isHostCliModelId(pick)) refusal = modelNotAvailable(pick!);
    return {
      models: rows,
      allModels: rows,
      side: "local",
      capabilities: pick && own ? new Map(hostCliCaps).set(pick, own) : hostCliCaps,
      signedOut: cliList === "ready" ? partsOf(listAccounts!).flatMap((part) => part.signedOut) : [],
      cliList,
      refusal,
      reload: () => {
        if (retryAccounts) retryAccounts();
        else if (listAccounts !== null) loadHostCliModels(listAccounts);
      },
      pickName: pick ? hostCliNames.get(pick) : undefined,
      cancelAntigravity,
      retryAntigravity: antigravityFailed() ? listAntigravity : undefined,
    };
    // `cliChanges` stands for the CLI parts.
  }, [local, web, hostedModels, cliChanges, listAccounts, retryAccounts, customModels, pick, openRouterOnly]);
}

/**
 * The message for the local backend's no-model refusal, in the active locale,
 * or null for any other error code.
 */
export function localModelRefusalMessage(code: string | null | undefined): string | null {
  return code && isLocalModelRefusal(code) ? tI18n(code) : null;
}

/**
 * Formerly loaded the CLI list that a local chat role mapped its model onto.
 * The chat hook still calls it until its own change lands (SKY-1209), so it
 * stays as a hook that does nothing.
 */
export function useLocalStatus(): void {}
