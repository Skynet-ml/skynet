"use client";

import * as React from "react";
import { fetchWithAuthRetry, getByokModels } from "@/shared/lib/api";
import { tI18n } from "@/shared/lib/i18n";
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
import { ACCOUNT_CLIS, ACCOUNTS_CHANGED_EVENT } from "../lib/cli-accounts";

// The host CLI list as the local backend gave it, with one CLI's part listed again in its place.
let hostCliList: HostCliModel[] = [];
// The menu rows of that list; the request path reads them so that it resolves a pick against the rows
// the menu shows. Null while a CLI's models of the chat's account are not known.
let hostCliRows: CatalogModel[] | null = null;
let hostCliCaps: ReadonlyMap<string, ReadonlySet<string>> = new Map();
// The accounts the list must be of (`listAccountsOf`); empty for the default accounts.
let hostCliAccounts = "";
let hostCliSignedOut: SignedOutCli[] = [];
// The last rows of the keys saved on this Mac (custom endpoints, then the
// OpenRouter key) the local backend gave, for the same reason.
let customRows: CatalogModel[] | null = null;
// Counts the saved-key changes, so a list requested before a change is not kept.
let customKeyChanges = 0;
onByokModelCatalogChange(() => {
  customRows = null;
  customKeyChanges += 1;
});
// Host CLI loads can overlap: an older answer must not replace a newer one.
let hostCliLoads = 0;
// The newest load that listed every CLI and answered, or 0.
let hostCliFullLoad = 0;
// For each CLI: the newest load that listed it alone or with the others, and the account it listed.
const hostCliAnswers = new Map<string, { load: number; account: string | null }>();
const hostCliPending = new Set<Promise<void>>();
const hostCliListeners = new Set<() => void>();

const ACCOUNT_PARAMS = { "claude-code": "claude_account", "codex-cli": "codex_account" } as const;

const listedAccount = (accounts: string, cli: string) =>
  Object.hasOwn(ACCOUNT_PARAMS, cli)
    ? new URLSearchParams(accounts).get(ACCOUNT_PARAMS[cli as keyof typeof ACCOUNT_PARAMS])
    : null;

/** Build the rows again after an answer or another account; no rows while an account's models are not known. */
function publishHostCliRows(): void {
  const known =
    hostCliFullLoad > 0 &&
    ACCOUNT_CLIS.every((cli) => hostCliAnswers.get(cli)?.account === listedAccount(hostCliAccounts, cli));
  hostCliRows = known ? hostCliCatalog(hostCliList) : null;
  if (!known) return;
  hostCliCaps = hostCliCapabilityMap(hostCliList);
  for (const tell of hostCliListeners) tell();
}

/** Ask the local backend for the models of every host CLI, or of `only`, for the list's accounts. */
async function fetchHostCliModels(only?: string): Promise<void> {
  const accounts = hostCliAccounts;
  const load = ++hostCliLoads;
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
  };
  const newer = (cli: string | null) => (hostCliAnswers.get(cli ?? "")?.load ?? 0) > load;
  if (only ? newer(only) : hostCliFullLoad > load) return;
  // The CLIs whose part of the list stays as it is.
  const stays = (cli: string | null) => (only ? cli !== only : newer(cli));
  hostCliList = inCliOrder([
    ...body.models.filter((row) => !stays(hostCliProvider(row.value))),
    ...hostCliList.filter((row) => stays(hostCliProvider(row.value))),
  ]);
  hostCliSignedOut = [
    ...(body.signed_out ?? []).filter((cli) => !stays(cli.provider)),
    ...hostCliSignedOut.filter((cli) => stays(cli.provider)),
  ];
  for (const cli of only ? [only] : ACCOUNT_CLIS)
    if (!newer(cli)) hostCliAnswers.set(cli, { load, account: listedAccount(accounts, cli) });
  if (!only) hostCliFullLoad = load;
  publishHostCliRows();
}

/** Load host CLI models and keep the request until it ends; a failed one leaves the rows as they are. */
function loadHostCliModels(only?: string): Promise<void> {
  const request: Promise<void> = fetchHostCliModels(only)
    .catch(() => undefined)
    .finally(() => hostCliPending.delete(request));
  hostCliPending.add(request);
  return request;
}

/** Set the accounts of the list, and return the CLIs that now use another one. */
function setHostCliAccounts(accounts: string): string[] {
  const changed = ACCOUNT_CLIS.filter(
    (cli) => listedAccount(accounts, cli) !== listedAccount(hostCliAccounts, cli),
  );
  hostCliAccounts = accounts;
  // Another account can have other models, so no turn resolves its pick against the old list.
  if (changed.length) publishHostCliRows();
  return changed;
}

/** The rows a turn resolves its pick against, after the loads that run now; empty when they fail. */
async function currentHostCliRows(): Promise<CatalogModel[]> {
  while (!hostCliRows && hostCliPending.size) await Promise.all(hostCliPending);
  if (!hostCliRows) await loadHostCliModels();
  return hostCliRows ?? [];
}

/**
 * List a CLI again because the user picked `model`. Only Antigravity needs it: its list opens a
 * browser sign-in when nobody is signed in, so no other list starts it.
 */
export function listPickedCli(model: string | null): void {
  if (isLocalMode() && hostCliProvider(model) === ANTIGRAVITY) void loadHostCliModels(ANTIGRAVITY);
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
 * The host CLI model a Local-side turn of `pick` runs, as the chip shows it:
 * the pick when the CLI list has it, else the list's first row.
 */
export function hostCliTurnModel(pick: string | null): string | null {
  return hostCliRows?.length ? localRequestModel(pick, localMenuModels(hostCliRows, null, null, pick)) : pick;
}

/**
 * The model id an agent request sends: the model the composer chip shows.
 * The Web side resolves the pick against the linked web account's catalog;
 * `openRouterOnly` keeps its OpenRouter rows. The Local side (`web` false)
 * resolves it against the rows its menu lists (localMenuModels). Hosted
 * builds send the composer's choice unchanged.
 */
export async function localAgentModel(
  model: string | null,
  web = false,
  openRouterOnly = false,
): Promise<string | null> {
  if (!isLocalMode()) return model;
  const catalog = await getHostedModelCatalog().catch(() => null);
  if (web) return webAgentModel(model, catalog?.models, openRouterOnly);
  const keys = customRows ?? (await loadCustomEndpointModels().catch(() => []));
  const cli = await currentHostCliRows();
  return localRequestModel(model, localMenuModels(cli, keys, catalog?.models, model));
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
    ...(hostCliRows ?? []),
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
 * names the chat's accounts for the list (`listAccountsOf`); empty for the default accounts.
 * `signedOut` lists the signed-out host CLIs, whose models "@" leaves out.
 */
export function useLocalAgentMenuModels(
  pick: string | null,
  web: boolean,
  openRouterOnly = false,
  listAccounts = "",
): {
  models: CatalogModel[] | undefined;
  allModels: CatalogModel[] | undefined;
  side: MenuSide | undefined;
  capabilities?: ReadonlyMap<string, ReadonlySet<string>>;
  signedOut?: readonly SignedOutCli[];
} {
  const local = isLocalMode();
  const [hostedModels, setHostedModels] = React.useState<CatalogModel[] | null>(
    () => cachedHostedCatalog()?.models ?? null,
  );
  const [hostedTries, setHostedTries] = React.useState(0);
  const [cliModels, setCliModels] = React.useState<CatalogModel[] | null>(() => hostCliRows);
  const [cliCaps, setCliCaps] = React.useState(() => hostCliCaps);
  const [signedOut, setSignedOut] = React.useState(() => hostCliSignedOut);
  const [providerChanges, setProviderChanges] = React.useState(0);
  const webRef = React.useRef(web);
  const accountsRef = React.useRef(listAccounts);
  React.useEffect(() => {
    if (!local) return;
    const show = () => {
      setCliModels(hostCliRows);
      setCliCaps(hostCliCaps);
      setSignedOut(hostCliSignedOut);
    };
    const reload = () => setProviderChanges((n) => n + 1);
    const onAccounts = (event: Event) => {
      const cli = (event as CustomEvent<string | undefined>).detail;
      if (!cli) reload();
      // Only a pick lists Antigravity (`listPickedCli`).
      else if (!webRef.current && cli !== ANTIGRAVITY) void loadHostCliModels(cli);
    };
    hostCliListeners.add(show);
    window.addEventListener(PROVIDERS_CHANGED_EVENT, reload);
    window.addEventListener(ACCOUNTS_CHANGED_EVENT, onAccounts);
    return () => {
      hostCliListeners.delete(show);
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, reload);
      window.removeEventListener(ACCOUNTS_CHANGED_EVENT, onAccounts);
    };
  }, [local]);
  const [customModels, setCustomModels] = React.useState<CatalogModel[] | null>(() => customRows);
  React.useEffect(() => {
    webRef.current = web;
    if (!local || web) return;
    // Each mount, switch to Local and provider change reloads it, so a new sign-in shows up.
    setHostCliAccounts(accountsRef.current);
    void loadHostCliModels();
  }, [local, web, providerChanges]);
  React.useEffect(() => {
    accountsRef.current = listAccounts;
    if (!local || web) return;
    // Another chat or account changes only the CLIs whose account differs.
    for (const cli of setHostCliAccounts(listAccounts)) void loadHostCliModels(cli);
  }, [local, web, listAccounts]);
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
    if (web) return { ...webMenuModels(hostedModels, pick, openRouterOnly), side: "web" };
    const rows = localMenuModels(cliModels, customModels, hostedModels, pick);
    const own = hostCliModelCapabilities(cliCaps, pick);
    const capabilities = pick && own ? new Map(cliCaps).set(pick, own) : cliCaps;
    return { models: rows, allModels: rows, side: "local", capabilities, signedOut };
  }, [local, web, hostedModels, cliModels, cliCaps, signedOut, customModels, pick, openRouterOnly]);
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
