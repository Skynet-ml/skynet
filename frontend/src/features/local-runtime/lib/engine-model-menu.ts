/** The engine's own model choice (`textGeneration` in the adapter) as the rows and the pick of Skynet's model menu. */
import { HOST_CLI_PROVIDERS, runCliLabel } from "@/shared/lib/cli-providers";
import type { TextGeneratorInfo } from "@/features/local-engine/types";
import type { CatalogModel } from "@/shared/types/api";
import { engineAccountId, type EngineAccountInfo } from "./engine-accounts";
import { engineRow, isEffort, type EngineCli, type EngineLists } from "./engine-models";
import { hostCliCatalog, type HostCliModel } from "./local-models";
import { textGeneratorRows } from "./text-generators";

export interface EngineModelChoice {
  readonly account: string;
  readonly model: string;
  readonly options?: Readonly<Record<string, string | boolean>>;
}

export interface EngineMenu {
  readonly models: CatalogModel[];
  readonly value: string;
  readonly effort: string | null;
  /** The engine's choice for a pick of the menu. */
  readonly choose: (value: string, effort: string | null) => EngineModelChoice | null;
}

/** Skynet's id of the CLI that an engine account belongs to: the reverse of `engineAccountId`. */
export function providerOfEngineAccount(account: string): string {
  if (account.startsWith("acp-")) return `acp:${account.slice("acp-".length)}`;
  const providers = Object.keys(HOST_CLI_PROVIDERS);
  return (
    providers.find((each) => engineAccountId(each) === account) ??
    providers.find((each) => account.startsWith(`${engineAccountId(each)}-`)) ??
    account
  );
}

/**
 * The menu for `current`, with the models that `choices` allows. The menu has no account pick, so a CLI shows
 * the account that is in use, or else its first signed-in one. A pick that no account lists keeps a row.
 * `generators`: the user's own model APIs, for the choices that take one.
 */
export function engineModelMenu(
  { clis, accounts }: EngineLists,
  choices: ReadonlyArray<{ readonly account: string; readonly models: readonly string[] }>,
  current: EngineModelChoice,
  generators: readonly TextGeneratorInfo[] = [],
): EngineMenu {
  const signedOut = new Set(
    accounts.filter((each: EngineAccountInfo) => each.signIn === "signed_out").map((each) => each.account),
  );
  const shown = new Map<string, EngineCli>();
  for (const cli of clis) {
    const inUse = cli.account === current.account;
    if (!inUse && (!cli.installed || signedOut.has(cli.account))) continue;
    if (!choices.some((each) => each.account === cli.account)) continue;
    const provider = providerOfEngineAccount(cli.account);
    if (inUse || !shown.has(provider)) shown.set(provider, cli);
  }
  const rows: HostCliModel[] = [];
  for (const [provider, cli] of shown) {
    const allowed = new Set(choices.find((each) => each.account === cli.account)?.models);
    const like: HostCliModel = {
      value: provider,
      label: "",
      provider,
      provider_label: runCliLabel(provider),
      reasoning_efforts: [],
      capabilities: [],
    };
    for (const model of cli.models) {
      // The other options of a model belong to the chat; this text needs none of them.
      if (allowed.has(model.id)) rows.push({ ...engineRow(provider, cli, model, [like]), options: [] });
    }
  }
  const ownApi = generators.find(({ id }) => id === current.account);
  const provider = ownApi ? ownApi.id : providerOfEngineAccount(current.account);
  const value = `${provider}/${current.model}`;
  const apiRows = generators.filter(({ enabled }) => enabled).flatMap((each) => textGeneratorRows(each));
  if (ownApi && !apiRows.some((row) => row.value === value)) {
    apiRows.push(...textGeneratorRows(ownApi, [{ id: current.model, name: current.model }]));
  }
  if (!ownApi && !rows.some((row) => row.value === value)) {
    rows.push({
      value,
      label: current.model,
      provider,
      provider_label: runCliLabel(provider),
      reasoning_efforts: [],
      capabilities: [],
    });
  }
  const effortOption = (cli: EngineCli | undefined, model: string) =>
    cli?.models.find((each) => each.id === model)?.options.find(isEffort);
  const own = effortOption(shown.get(provider), current.model);
  const effort = own && current.options?.[own.id];
  return {
    models: [...hostCliCatalog(rows), ...apiRows],
    value,
    // The menu gives "none" back as no level, and that would change the choice without a click.
    effort: typeof effort === "string" && effort !== "none" ? effort : null,
    choose(next, level) {
      const [cliId, model] = [next.slice(0, next.indexOf("/")), next.slice(next.indexOf("/") + 1)];
      if (generators.some(({ id }) => id === cliId)) return { account: cliId, model };
      const cli = shown.get(cliId);
      if (!cli) return null;
      const option = effortOption(cli, model);
      const known = level && option?.choices.some(({ id }) => id === level);
      return { account: cli.account, model, ...(option && known ? { options: { [option.id]: level } } : {}) };
    },
  };
}
