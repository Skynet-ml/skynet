/** Limits from outside the CLIs: the user's own HTTP address, or a CLIProxyAPI hub with its accounts. */
import type { Context } from "./context.ts";
import {
  id,
  secretForUrlOrSaved,
  usageSourceId,
  usageSourceKeyProblem,
  usageSourceName,
  usageSourceUrlProblem,
  usageSourceWithUrl,
  WS_METHODS,
  type RpcStreamValue,
  type RpcSuccess,
} from "./t3.ts";
import { LocalChatError, type UsageSource, type UsageSourceAccount, type UsageSourceInput, type UsageSourcesApi } from "./types.ts";

type Sources = RpcSuccess<typeof WS_METHODS.serverGetSettings>["usageLimitSources"];
type Source = Sources[keyof Sources];
type SourceId = keyof Sources;
type Reading = Extract<RpcStreamValue<typeof WS_METHODS.subscribeServerConfig>, { type: "usageLimitSourcesUpdated" }>["payload"]["sources"][number];

const WAIT_MS = 5_000;
const MAX_NAME = 64;
const MAX_URL = 2048;
const MAX_KEY = 4096;

const invalid = (message: string) => new LocalChatError("invalid", message);

function requireSource({ name, kind, url, key }: UsageSourceInput) {
  const label = typeof name === "string" ? name.trim() : "";
  if (label.length > MAX_NAME) throw invalid(`The name has ${MAX_NAME} characters or less.`);
  if (kind !== "http" && kind !== "cliproxy") throw invalid("The kind is http or cliproxy.");
  const address = typeof url === "string" ? url.trim() : "";
  const problem = address.length > MAX_URL ? "The address is too long." : usageSourceUrlProblem(address);
  if (problem) throw invalid(problem);
  if (key !== undefined && (typeof key !== "string" || key.length > MAX_KEY)) throw invalid("The key is a text.");
  return { ...(label ? { label } : {}), kind, url: address, key: key?.trim() ?? "" };
}

const toLimit = ({ kind, label, usedPercent, resetsAt, ...more }: Reading["accounts"][number]["usageLimits"]["windows"][number]) => ({
  kind,
  label,
  modelIds: more.modelIds ?? null,
  usedPercent: usedPercent ?? null,
  resetsAt: resetsAt ?? null,
});

const toAccounts = ({ accounts, quotaAccounts }: Reading): readonly UsageSourceAccount[] => [
  ...accounts.map(({ id: account, driver, email, plan, usageLimits }) => ({
    id: account,
    name: email ?? account,
    driver,
    plan: plan ?? null,
    limits: usageLimits.windows.map(toLimit),
    unavailable: usageLimits.unavailable ? (usageLimits.unavailable.message ?? usageLimits.unavailable.reason) : null,
    resetCredits: usageLimits.resetCredits?.availableCount ?? 0,
    nextCreditId: usageLimits.resetCredits?.nextCreditId ?? null,
    creditExpiresAt: usageLimits.resetCredits?.nextExpiresAt ?? null,
  })),
  ...(quotaAccounts ?? []).map(({ id: account, label, windows }) => ({
    id: account,
    name: label,
    driver: null,
    plan: null,
    limits: windows.map(toLimit),
    unavailable: null,
    resetCredits: 0,
    nextCreditId: null,
    creditExpiresAt: null,
  })),
];

export function createUsageSources({ connection }: Pick<Context, "connection">, waitMs = WAIT_MS): UsageSourcesApi {
  const saved = async () => (await connection.call(WS_METHODS.serverGetSettings, {})).usageLimitSources;
  const update = (entry: Record<string, unknown>) => connection.call(WS_METHODS.serverUpdateSettings, { patch: { usageLimitSources: entry as never } });

  /** What T3 read last. T3 sends it first on this stream, and has no call for it. */
  async function readings(): Promise<readonly Reading[]> {
    let stop = () => {};
    let timer: NodeJS.Timeout | undefined;
    try {
      return await new Promise((resolve, reject) => {
        timer = setTimeout(() => reject(new LocalChatError("disconnected", "T3 did not send its usage sources in time.")), waitMs);
        stop = connection.subscribe(
          WS_METHODS.subscribeServerConfig,
          () => ({ usageLimitSources: true }),
          (event) => {
            if (event.type === "usageLimitSourcesUpdated") resolve(event.payload.sources);
          },
          reject,
        );
      });
    } finally {
      clearTimeout(timer);
      stop();
    }
  }

  function find(sources: Sources, source: string): Source {
    const found = Object.hasOwn(sources, source) ? sources[source as SourceId] : undefined;
    if (!found) throw new LocalChatError("not_found", "This usage source is not in the settings.");
    return found;
  }

  async function list(): Promise<readonly UsageSource[]> {
    // The settings come last: a source that was removed meanwhile must not come back with its old reading.
    const read = await readings();
    return Object.entries(await saved()).map(([key, source]) => {
      const reading = source.enabled ? read.find((entry) => entry.id === key) : undefined;
      return {
        id: key,
        name: usageSourceName(source),
        label: source.label ?? null,
        kind: source.kind,
        url: source.url,
        hasKey: source.managementKey !== "",
        enabled: source.enabled,
        checkedAt: reading?.checkedAt ?? null,
        error: reading?.error ?? null,
        unread: [...(reading?.unreadProviders ?? [])],
        accounts: reading ? toAccounts(reading) : [],
      };
    });
  }

  async function refresh() {
    await connection.call(WS_METHODS.serverRefreshProviders, { limitsOnly: true });
    return list();
  }

  return {
    list,
    refresh,

    async save(input) {
      const { key, ...wanted } = requireSource(input);
      const sources = await saved();
      const old = input.id === undefined ? null : find(sources, input.id);
      const taken = usageSourceWithUrl(sources, wanted, input.id as SourceId | undefined);
      if (taken) throw invalid(`${usageSourceName(taken)} already uses this address.`);
      // T3 sends a stored key only to the address that it was stored for.
      const secret = secretForUrlOrSaved(old && { url: old.url, secret: old.managementKey }, wanted.url, key);
      const problem = usageSourceKeyProblem(wanted.kind, secret);
      if (problem) throw invalid(problem);
      const source = input.id ?? usageSourceId(wanted.url, sources, wanted.kind);
      await update({ [source]: { ...wanted, managementKey: secret.value, enabled: old?.enabled ?? true } });
      return refresh();
    },

    async setEnabled(source, enabled) {
      await update({ [source]: { ...find(await saved(), source), enabled } });
      return enabled ? refresh() : list();
    },

    async remove(source) {
      find(await saved(), source);
      await update({ [source]: null });
      return list();
    },

    async redeemReset(source, account, creditId) {
      const { outcome, warning } = await connection.call(WS_METHODS.providerConsumeResetCredit, {
        sourceId: id(source),
        accountId: account,
        creditId: id(creditId),
      });
      return { outcome, warning: warning ?? null };
    },
  };
}
