"use client";

import * as React from "react";
import { fetchWithAuthRetry, getByokModels } from "@/shared/lib/api";
import { I18N_KEY, tI18n } from "@/shared/lib/i18n";
import { msg } from "@/shared/lib/messages";
import { modelDisplayName } from "@/shared/lib/model-provider";
import {
  cachedHostedCatalog,
  getHostedModelCatalog,
  onByokModelCatalogChange,
} from "@/shared/lib/model-catalog";
import { noteCliModels, runCliLabel } from "@/shared/lib/cli-providers";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { supportsEffortSlider } from "@/shared/lib/model-efforts";
import { noteModelOptions } from "@/shared/lib/model-options";
import { CHAT_MODES, type ChatMode } from "@/shared/lib/chat-mode";
import type { CatalogModel } from "@/shared/types/api";
import {
  customEndpointCatalog,
  ANTIGRAVITY,
  ANTIGRAVITY_DEFAULT,
  CURSOR,
  type HostCliModel,
  hostCliCapabilityMap,
  hostCliCatalog,
  hostCliModeMap,
  hostCliProvider,
  inCliOrder,
  isHostCliModelId,
  isLocalModelRefusal,
  keyRetryDelayMs,
  localMenuModels,
  localRequestModel,
  ofHostCliModel,
  openRouterKeyCatalog,
  replacedPickEffort,
  webAgentModel,
  webMenuModels,
  type MenuSide,
  type SignedOutCli,
} from "../lib/local-models";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import { ACCOUNT_CLIS, ACCOUNTS_CHANGED_EVENT, listAccountsOf } from "../lib/cli-accounts";
import { type CliModelNote, engineHasAntigravity, engineModelNotes, readEngineLists, withEngineModels } from "../lib/engine-models";
import { loadAccounts } from "./use-cli-accounts";

/** Whether the CLI rows of a chat's accounts are known, still load, or did not load. */
export type CliListState = "ready" | "loading" | "failed";

/**
 * All that is known of one CLI for one account and one sign-in. A change to the account or its
 * sign-in makes a new record, so an old list, failure or load can never count for it.
 */
interface CliRecord {
  state: CliListState;
  /** The number of the load that gave the rows, or the number at which the record began. Older answers are dropped. */
  since: number;
  /** The loads that can bring the first list. The record fails only when the last one of them fails. */
  asks: Set<number>;
  rows: HostCliModel[];
  signedOut: SignedOutCli[];
  /** What the list lacks, from the engine. */
  note?: CliModelNote | null;
}
// By CLI and account (`recordKey`), so a list is only ever built from the records of the accounts that ask for it.
const hostCliRecords = new Map<string, CliRecord>();
// Stands for "which CLIs this Mac has": only a load of every CLI answers it.
const EVERY_CLI = "*";
const EVERY_CLI_KEY = `${EVERY_CLI}@`;
// Numbers the loads and the new records, in their order.
let hostCliNumber = 0;
// The last list of Antigravity's own models. Only the user starts it, and no other list ends it.
let antigravityList: CliListState = "ready";
// What a model's CLI can do and the model's name do not depend on the account.
let hostCliCaps: ReadonlyMap<string, ReadonlySet<string>> = new Map();
let hostCliModes: ReadonlyMap<string, readonly ChatMode[]> = new Map();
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

const ACCOUNT_PARAMS = {
  "claude-code": "claude_account",
  "codex-cli": "codex_account",
  pi: "pi_account",
  opencode: "opencode_account",
  fx: "fx_account",
  antigravity: "antigravity_account",
  "acp:factory-droid": "droid_account",
} as const;

/** The account of `cli` that the query `accounts` names; null for its default one. */
const accountIn = (cli: string, accounts: string): string | null =>
  Object.hasOwn(ACCOUNT_PARAMS, cli)
    ? new URLSearchParams(accounts).get(ACCOUNT_PARAMS[cli as keyof typeof ACCOUNT_PARAMS])
    : null;

/**
 * The key of a CLI's record: the CLI and, for a CLI with accounts, the account that `accounts` names.
 * OpenCode's models also depend on the folder. It is escaped, so it adds no other "@" or "?".
 */
function recordKey(cli: string, accounts: string): string {
  const query = new URLSearchParams(accounts);
  const account = accountIn(cli, accounts);
  const folder = cli === "opencode" ? query.get("folder") : null;
  return `${cli}@${account ?? ""}${folder ? `?${encodeURIComponent(folder)}` : ""}`;
}
const cliOf = (key: string) => key.slice(0, key.lastIndexOf("@"));

const newRecord = (since: number): CliRecord => ({ state: "loading", since, asks: new Set(), rows: [], signedOut: [] });

/** The CLIs in the list of `accounts`, each with its record's key. */
const listKeys = (accounts: string): string[] => [
  ...new Set([EVERY_CLI, ...ACCOUNT_CLIS, ...[...hostCliRecords.keys()].map(cliOf)].map((cli) => recordKey(cli, accounts))),
];

const recordsOf = (accounts: string) => listKeys(accounts).map((key) => hostCliRecords.get(key));

/** Whether the list of `accounts` is known, still loads, or did not load. */
function hostCliState(accounts: string | null): CliListState {
  const states = accounts === null ? [] : recordsOf(accounts).map((record) => record?.state);
  if (states.includes("failed")) return "failed";
  return states.length && states.every((state) => state === "ready") ? "ready" : "loading";
}

/** The CLI rows of `accounts`, or null while one of their records has no list. */
function hostCliRowsOf(accounts: string | null): CatalogModel[] | null {
  if (accounts === null || hostCliState(accounts) !== "ready") return null;
  return hostCliCatalog(inCliOrder(recordsOf(accounts).flatMap((record) => record!.rows)));
}

/** Ask the local backend for the models of every CLI, or of `only`, and keep them under `accounts`. */
async function fetchHostCliModels(load: number, accounts: string, only?: string): Promise<void> {
  const query = new URLSearchParams(accounts);
  if (only) query.set("provider", only);
  const search = query.size ? `?${query}` : "";
  const [res, engine] = await Promise.all([
    fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/host-cli/models${search}`, { method: "GET" }),
    readEngineLists(),
  ]);
  if (!res.ok) throw new Error(`host CLI models: ${res.status}`);
  const body = (await res.json()) as {
    models: HostCliModel[];
    signed_out?: SignedOutCli[];
    failed?: boolean;
  };
  if (body.failed) throw new Error(`host CLI models: ${only} did not list them`);
  body.models = withEngineModels(body.models, engine, (cli) => accountIn(cli, accounts));
  // Its sign-in can take minutes. A list of every CLI in that time has only Antigravity's default.
  if (only === ANTIGRAVITY) load = ++hostCliNumber;
  const signedOut = body.signed_out ?? [];
  const answered = [...body.models.map((row) => hostCliProvider(row.value)), ...signedOut.map((cli) => cli.provider)];
  const every = hostCliRecords.get(EVERY_CLI_KEY)?.since ?? 0;
  // A list of every CLI also says which CLIs are gone.
  const keys = only
    ? [recordKey(only, accounts)]
    : new Set([...listKeys(accounts), ...answered.flatMap((cli) => (cli ? [recordKey(cli, accounts)] : []))]);
  for (const key of keys) {
    const record = hostCliRecords.get(key) ?? newRecord(every);
    if (load < record.since) continue;
    const cli = cliOf(key);
    hostCliRecords.set(key, {
      ...newRecord(load),
      state: "ready",
      rows: body.models.filter((row) => hostCliProvider(row.value) === cli),
      signedOut: signedOut.filter((row) => row.provider === cli),
      note: engineModelNotes(cli, engine, accountIn(cli, accounts)),
    });
  }
  hostCliCaps = new Map([...hostCliCaps, ...hostCliCapabilityMap(body.models)]);
  hostCliModes = new Map([...hostCliModes, ...hostCliModeMap(body.models)]);
  for (const row of body.models) hostCliNames.set(row.value, row.label);
  noteCliModels(body.models);
  noteModelOptions(body.models);
}

/** Load the models of every CLI, or of `only`, for `accounts`. A failed load keeps the lists that are known. */
function loadHostCliModels(accounts: string, only?: string): void {
  const load = ++hostCliNumber;
  const keys = only ? [recordKey(only, accounts)] : listKeys(accounts);
  for (const key of keys) {
    const record = hostCliRecords.get(key) ?? newRecord(load);
    hostCliRecords.set(key, record);
    record.asks.add(load);
    if (record.state === "failed") record.state = "loading";
  }
  const end = () => {
    for (const key of keys) {
      const record = hostCliRecords.get(key)!;
      if (record.asks.delete(load) && !record.asks.size && record.state === "loading") record.state = "failed";
    }
    tellHostCliListeners();
  };
  void fetchHostCliModels(load, accounts, only).then(end, end);
  tellHostCliListeners();
}

/** After a change to the accounts or sign-ins of `cli`, or of any CLI, begin a new record for each account. */
function forgetHostCliLists(cli?: string): void {
  const since = ++hostCliNumber;
  for (const key of hostCliRecords.keys()) if (!cli || cliOf(key) === cli) hostCliRecords.set(key, newRecord(since));
}

/** The CLI whose lists an accounts event ends: undefined for every CLI, null for none. */
function changedCli(event: Event): string | null | undefined {
  const cli = (event as CustomEvent<string | null>).detail ?? undefined;
  // Antigravity's models stay, and only a pick lists them again (`listPickedCli`). Settings signs its first
  // account in and out only for runs; a chat has a profile of its own (antigravity.py).
  return cli === ANTIGRAVITY ? null : cli;
}

// Not in the hook: a sign-in or an update can end while no menu is on screen, for example on the
// Terms page. These listeners come before the hook's, so the hook always loads into new records.
if (typeof window !== "undefined") {
  window.addEventListener(PROVIDERS_CHANGED_EVENT, () => forgetHostCliLists());
  window.addEventListener(ACCOUNTS_CHANGED_EVENT, (event) => {
    const cli = changedCli(event);
    if (cli !== null) forgetHostCliLists(cli);
  });
}

/**
 * Load what the list of `accounts` lacks and no load brings, and also the CLIs whose account differs
 * from `before`. This never starts Antigravity: only a load of every CLI brings what its account listed last.
 * Cursor's models also come only with such a load.
 */
function loadMissing(accounts: string, before = accounts): void {
  const missing = listKeys(accounts).filter((key) => {
    const record = hostCliRecords.get(key);
    return (record?.state !== "ready" && !record?.asks.size) || recordKey(cliOf(key), before) !== key;
  });
  if (missing.some((key) => key === EVERY_CLI_KEY || [ANTIGRAVITY, CURSOR].includes(cliOf(key)))) loadHostCliModels(accounts);
  else for (const key of missing) loadHostCliModels(accounts, cliOf(key));
}

/**
 * The rows a turn on `accounts` resolves its pick against, after the loads that bring them. After a
 * change to the account the turn asks again: once for each change. A failed load ends the wait, but
 * a failure from before the turn does not.
 */
async function awaitHostCliRows(accounts: string): Promise<CatalogModel[]> {
  for (let waited = false; ; waited = true) {
    const rows = hostCliRowsOf(accounts);
    if (rows) return rows;
    if (waited && hostCliState(accounts) === "failed") throw new ModelNotSentError("cli_models.load_failed");
    loadMissing(accounts);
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

/** The query of the Antigravity account in the chat on screen; empty for its default account. */
function antigravityQuery(): string {
  const account = new URLSearchParams(shownAccounts ?? "").get(ACCOUNT_PARAMS[ANTIGRAVITY]);
  return account ? new URLSearchParams({ [ACCOUNT_PARAMS[ANTIGRAVITY]]: account }).toString() : "";
}

/** Whether a sign-in or sign-out in Settings can change what the menu says of the chat's Antigravity account. */
const antigravityChanged = () =>
  !!antigravityQuery() || !!hostCliRecords.get(recordKey(ANTIGRAVITY, ""))?.signedOut.length;

/** List Antigravity's models for a user action, one list at a time. The user may have to sign in for it. */
function listAntigravity(): void {
  if (antigravityList === "loading") return;
  const end = (state: CliListState) => {
    antigravityList = state;
    tellHostCliListeners();
  };
  end("loading");
  void fetchHostCliModels(0, antigravityQuery(), ANTIGRAVITY).then(
    () => end("ready"),
    () => end("failed"),
  );
}

/** Whether the last list of Antigravity's models failed, while the menu has Antigravity. */
const antigravityFailed = () =>
  antigravityList === "failed" && !!hostCliRecords.get(recordKey(ANTIGRAVITY, antigravityQuery()))?.rows.length;

/**
 * List a CLI again because the user picked `model`. Only Antigravity needs it: its list opens a
 * browser sign-in when nobody is signed in, so no other list starts it.
 */
export function listPickedCli(model: string | null): void {
  if (isLocalMode() && hostCliProvider(model) === ANTIGRAVITY && !engineHasAntigravity()) listAntigravity();
}

/** The lists that a turn's model came from: their accounts, and the last load or new record before the turn. */
export interface TurnLists {
  accounts: string;
  at: number;
}

/**
 * Mark a CLI as signed out when a turn's error says so, as its next list would. This loads nothing.
 * A record from after the turn's start is of a newer list or sign-in, so it stays.
 */
export function noteTurnRefusal(turn: TurnLists | null, code?: string, params?: Record<string, unknown>): void {
  const signedOut =
    code === I18N_KEY.AGENT_CLI_ACCOUNT_SIGNED_OUT || code === I18N_KEY.AGENT_CLI_ACCOUNT_SIGNED_OUT_UNKNOWN;
  if (!turn || !signedOut) return;
  const cli = String(params?.provider);
  const key = recordKey(cli, turn.accounts);
  const record = hostCliRecords.get(key);
  if (record?.state !== "ready" || record.since > turn.at || !record.rows.length) return;
  // A list without an account name is of the CLI's one account.
  const listed = key.slice(cli.length + 1).split("?", 1)[0];
  if (listed && listed !== params?.account) return;
  hostCliRecords.set(key, {
    ...newRecord(++hostCliNumber),
    state: "ready",
    rows: cli === ANTIGRAVITY ? record.rows.filter((row) => row.value === ANTIGRAVITY_DEFAULT) : record.rows,
    signedOut: [{ provider: cli, provider_label: record.rows[0]!.provider_label ?? runCliLabel(cli) }],
  });
  tellHostCliListeners();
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
  return ofHostCliModel(hostCliCaps, model) ?? null;
}

/** The chat modes that the CLI behind `model` can run; all of them for any other model. */
export function hostCliChatModes(model: string | null | undefined): readonly ChatMode[] {
  return ofHostCliModel(hostCliModes, model) ?? CHAT_MODES;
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
 * another CLI by itself. `listed` gets the lists that the model came from, for `noteTurnRefusal`.
 * Hosted builds send the composer's choice unchanged.
 */
export async function localAgentModel(
  model: string | null,
  web = false,
  openRouterOnly = false,
  of?: {
    chat: string | null;
    picks: Readonly<Record<string, string>>;
    folder?: string | null;
    listed?: (lists: TurnLists) => void;
  },
): Promise<string | null> {
  if (!isLocalMode()) return model;
  const catalog = await getHostedModelCatalog().catch(() => null);
  if (web) return webAgentModel(model, catalog?.models, openRouterOnly);
  const keys = customRows ?? (await loadCustomEndpointModels().catch(() => []));
  const others = localMenuModels(null, keys, catalog?.models, model);
  if (model && others.some((row) => row.value === model)) return localRequestModel(model, others);
  const accounts = of
    ? await loadAccounts(of.chat).then(
        ({ data }) => listAccountsOf(data, of.picks, of.folder),
        () => null,
      )
    : "";
  if (accounts === null) throw new ModelNotSentError("cli_models.load_failed");
  const cliRows = await awaitHostCliRows(accounts);
  of?.listed?.({ accounts, at: hostCliNumber });
  const rows = localMenuModels(cliRows, keys, catalog?.models, model);
  if (isHostCliModelId(model) && !rows.some((row) => row.value === model)) throw modelNotAvailable(model!);
  return localRequestModel(model, rows);
}

/**
 * The menu row of the model that a turn of `pick` runs on, for the turn's own
 * side. On the Local side only a key saved on this Mac gives a row.
 */
export async function localTurnRow(
  pick: string | null,
  web: boolean,
): Promise<CatalogModel | undefined> {
  const sent = await localAgentModel(pick, web);
  const rows = web ? cachedHostedCatalog()?.models : customRows;
  return rows?.find((row) => row.value === sent);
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
  /** What the lists of the shown CLIs lack. */
  notes?: readonly CliModelNote[];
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
  // Counts the changes of the CLI records, which live outside React.
  const [cliChanges, showCliChange] = React.useReducer((n: number) => n + 1, 0);
  const [providerChanges, setProviderChanges] = React.useState(0);
  // What the last list was asked for; null after the Web side, whose return loads it again.
  const askedRef = React.useRef<{ changes: number; accounts: string } | null>(null);
  React.useEffect(() => {
    if (!local) return;
    const reload = () => setProviderChanges((n) => n + 1);
    const onAccounts = (event: Event) => {
      const cli = changedCli(event);
      if (cli === undefined) reload();
      else if (shownAccounts === null) return;
      else if (cli !== null) loadHostCliModels(shownAccounts, cli);
      // A load of every CLI does not start Antigravity.
      else if (antigravityChanged()) loadHostCliModels(shownAccounts);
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
    if (asked?.changes !== providerChanges) loadHostCliModels(shownAccounts);
    else loadMissing(shownAccounts, asked.accounts);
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
    const cancelAntigravity = antigravityList === "loading" ? () => void cancelAntigravityList() : undefined;
    if (web) return { ...webMenuModels(hostedModels, pick, openRouterOnly), side: "web", cancelAntigravity };
    const cliList = retryAccounts ? "failed" : hostCliState(listAccounts);
    const rows = localMenuModels(hostCliRowsOf(listAccounts), customModels, hostedModels, pick);
    const own = ofHostCliModel(hostCliCaps, pick);
    const listed = !!pick && rows.some((row) => row.value === pick);
    let refusal: ModelNotSentError | null = null;
    if (cliList === "failed" && !listed) refusal = new ModelNotSentError("cli_models.load_failed");
    else if (cliList === "ready" && !listed && isHostCliModelId(pick)) refusal = modelNotAvailable(pick!);
    return {
      models: rows,
      allModels: rows,
      side: "local",
      capabilities: pick && own ? new Map(hostCliCaps).set(pick, own) : hostCliCaps,
      signedOut: cliList === "ready" ? recordsOf(listAccounts!).flatMap((record) => record!.signedOut) : [],
      notes: cliList === "ready" ? recordsOf(listAccounts!).flatMap((record) => (record!.rows.length && record!.note) || []) : [],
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
    // `cliChanges` stands for the CLI records.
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
