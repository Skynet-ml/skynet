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
  type HostCliModel,
  hostCliCapabilityMap,
  hostCliCatalog,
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
import { ACCOUNTS_CHANGED_EVENT } from "../lib/cli-accounts";

// The last host CLI list the local backend gave; the request path reads it
// so that it resolves a pick against the rows the menu shows.
let hostCliRows: CatalogModel[] | null = null;
let hostCliCaps = new Map<string, ReadonlySet<string>>();
// The accounts of that list (`listAccountsOf`); empty for the default accounts.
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
let hostCliRowsLoad = 0;

/** Load the signed-in host CLI's models; empty when it is missing or signed out. */
async function loadHostCliModels(accounts = hostCliAccounts): Promise<CatalogModel[]> {
  if (accounts !== hostCliAccounts) {
    hostCliAccounts = accounts;
    // Another account can have other models, so no turn resolves its pick against the old list.
    hostCliRows = null;
  }
  const load = ++hostCliLoads;
  const query = accounts ? `?${accounts}` : "";
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/host-cli/models${query}`, {
    method: "GET",
  });
  if (!res.ok) throw new Error(`host CLI models: ${res.status}`);
  const body = (await res.json()) as {
    models: HostCliModel[];
    signed_out?: SignedOutCli[];
  };
  if (accounts !== hostCliAccounts) return hostCliRows ?? loadHostCliModels();
  if (hostCliRows && load < hostCliRowsLoad) return hostCliRows;
  hostCliRowsLoad = load;
  hostCliRows = hostCliCatalog(body.models);
  hostCliCaps = hostCliCapabilityMap(body.models);
  hostCliSignedOut = body.signed_out ?? [];
  return hostCliRows;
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
  return (model && hostCliCaps.get(model)) || null;
}

/**
 * The host CLI model a Local-side turn of `pick` runs, as the chip shows it:
 * the pick when the CLI list has it, else the list's first row.
 */
export function hostCliTurnModel(pick: string | null): string | null {
  return hostCliRows?.length ? webAgentModel(pick, hostCliRows) : pick;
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
  const cli = hostCliRows ?? (await loadHostCliModels().catch(() => []));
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
  React.useEffect(() => {
    if (!local) return;
    const bump = () => setProviderChanges((n) => n + 1);
    const events = [PROVIDERS_CHANGED_EVENT, ACCOUNTS_CHANGED_EVENT];
    for (const name of events) window.addEventListener(name, bump);
    return () => {
      for (const name of events) window.removeEventListener(name, bump);
    };
  }, [local]);
  const [customModels, setCustomModels] = React.useState<CatalogModel[] | null>(() => customRows);
  React.useEffect(() => {
    if (!local || web) return;
    let active = true;
    // Each mount, switch to Local and provider change reloads it, so a new sign-in shows up.
    loadHostCliModels(listAccounts)
      .then((rows) => {
        if (!active) return;
        setCliModels(rows);
        setCliCaps(hostCliCaps);
        setSignedOut(hostCliSignedOut);
      })
      .catch(() => undefined);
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
  }, [local, web, providerChanges, listAccounts]);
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
    return { models: rows, allModels: rows, side: "local", capabilities: cliCaps, signedOut };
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
