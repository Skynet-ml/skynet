/** The services that keep repositories: what is installed and signed in, a new repository for a chat folder, and the default merge method. */
import { repositoryFolder } from "./chat-folder.ts";
import type { Context } from "./context.ts";
import { inOrder } from "./in-order.ts";
import { changeProjectSettings, projectSettings } from "./project-settings.ts";
import {
  accountRuleChange,
  hostAccountSettings,
  hostAccountsUpdate,
  id,
  newOverrideAccount,
  Option,
  readHostCredentialSettings,
  sourceControlClients,
  WS_METHODS,
  type RpcInput,
} from "./t3.ts";
import { LocalChatError, type PullMergeMethod, type SourceControlApi } from "./types.ts";

type Kind = RpcInput<typeof WS_METHODS.sourceControlPublishHost>["provider"];
const METHODS: readonly PullMergeMethod[] = ["merge", "squash", "rebase", "fast-forward"];
/** The services whose programs can hold more than one account. */
const CHOOSES_ACCOUNT = ["github", "tanstack-source"];
const HOST = /^[a-z0-9.-]{1,253}(?::\d{1,5})?$/;
const OWNER = /^[^/\s]+$/;
const NAME = /^[^/\s]+(?:\/[^/\s]+)+$/;

const invalid = (message: string) => new LocalChatError("invalid", message);
const toKind = (value: unknown): Kind => {
  if (typeof value !== "string" || !/^[a-z][a-z0-9-]{0,63}$/.test(value)) throw invalid("The name of the service is not valid.");
  return id<Kind>(value);
};

/** The service and the host of a choice. */
function toHost(kind: string, host: unknown): readonly [Kind, string] {
  const service = toKind(kind);
  const name = typeof host === "string" ? host.trim().toLowerCase() : "";
  if (!CHOOSES_ACCOUNT.includes(service) || !HOST.test(name)) throw invalid("This service has no choice of an account.");
  return [service, name];
}

export function createSourceControl(context: Context): SourceControlApi {
  const { connection, shell } = context;
  const ordered = inOrder();
  /** T3 replaces all hosts of a service, so its own helper sends the other hosts and rules back as they are. */
  const changeHost = (kind: Kind, host: string, change: Parameters<typeof hostAccountsUpdate>[3]) =>
    ordered(async () => {
      const settings = await connection.call(WS_METHODS.serverGetSettings, {});
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: hostAccountsUpdate(settings, kind, host, change) });
    });
  return {
    async discover() {
      const [{ versionControlSystems, sourceControlProviders }, settings] = await Promise.all([
        connection.call(WS_METHODS.serverDiscoverSourceControl, {}),
        connection.call(WS_METHODS.serverGetSettings, {}),
      ]);
      const toTool = ({ kind, label, status, version }: { readonly kind: string; readonly label: string; readonly status: "available" | "missing"; readonly version: Option.Option<string> }) => ({
        kind,
        label,
        available: status === "available",
        version: Option.getOrNull(version),
      });
      return {
        tools: versionControlSystems.filter((tool) => tool.implemented).map(toTool),
        hosts: sourceControlProviders.map(({ auth, ...provider }) => {
          const host = Option.getOrNull(auth.host);
          const account = Option.getOrNull(auth.account);
          const one = account !== null ? [{ host: host ?? "", account, active: true }] : [];
          const definition = CHOOSES_ACCOUNT.includes(provider.kind) ? sourceControlClients.find(provider.kind) : undefined;
          const saved = readHostCredentialSettings(settings, provider.kind).hosts;
          return {
            ...toTool(provider),
            offered: settings.offeredSourceControlProviders[provider.kind] ?? provider.kind === "github",
            choices: (definition ? hostAccountSettings(definition, saved, auth, shell.repositoryIdentities()) : []).map(({ group, choice, enabled, overrides, showOverrides, candidates }) => {
              const newRule = (kind: "owner" | "repository") => (name: string) => {
                const first = newOverrideAccount(group, choice, kind, name);
                return first === null ? [] : [{ kind, name, account: first }];
              };
              return {
                host: group.host,
                on: enabled,
                account: choice?.account ?? null,
                accounts: group.selectable,
                broken: group.broken.map((item) => item.account),
                variable: group.environmentVariable,
                rules: showOverrides ? overrides : null,
                newRules: group.selectable.length > 1 ? [...candidates.owners.flatMap(newRule("owner")), ...candidates.repositories.flatMap(newRule("repository"))] : [],
              };
            }),
            signedIn: auth.status === "unknown" ? null : auth.status === "authenticated",
            accounts: auth.accounts?.length ? auth.accounts.filter((item) => item.authenticated).map((item) => ({ host: item.host, account: item.account, active: item.active })) : one,
          };
        }),
      };
    },

    async setOffered({ kind, on }) {
      if (typeof on !== "boolean") throw invalid("The value is true or false.");
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { offeredSourceControlProviders: { [toKind(kind)]: on } } });
    },

    async setAccount({ kind, host, account, rule }) {
      const [service, name] = toHost(kind, host);
      if (account !== null && (typeof account !== "string" || !account.trim())) throw invalid("The account is a name or null.");
      if (!rule) return changeHost(service, name, () => ({ account }));
      const fits = rule.kind === "owner" ? OWNER.test(rule.name) : rule.kind === "repository" && NAME.test(rule.name);
      if (!fits || !sourceControlClients.find(service)?.credentials?.accountRules) throw invalid("This service has no such rule.");
      await changeHost(service, name, (choice) => accountRuleChange(choice, rule.kind, rule.name, account));
    },

    async setHostOn({ kind, host, on }) {
      if (typeof on !== "boolean") throw invalid("The value is true or false.");
      await changeHost(...toHost(kind, host), () => ({ enabled: on }));
    },

    async publishHost(chatId, kind, repository) {
      const { host } = await connection.call(WS_METHODS.sourceControlPublishHost, { cwd: await repositoryFolder(context, chatId, repository), provider: toKind(kind) });
      return host;
    },

    async publish(chatId, { kind, name, visibility, host, repository }) {
      if (typeof name !== "string" || !NAME.test(name.trim())) throw invalid('The name of the new repository is "owner/name".');
      if (visibility !== "private" && visibility !== "public") throw invalid("The new repository is private or public.");
      const made = await connection.call(WS_METHODS.sourceControlPublishRepository, {
        cwd: await repositoryFolder(context, chatId, repository),
        provider: toKind(kind),
        repository: name.trim(),
        visibility,
        ...(host ? { expectedHost: host } : {}),
      });
      return { url: made.repository.url, branch: made.branch, remote: made.remoteName, pushed: made.status === "pushed" };
    },

    async mergeMethod(project) {
      const { general, own } = await projectSettings(connection, project ?? "");
      return { general: general.pullRequestMergeMethod ?? null, own: own.pullRequestMergeMethod ?? null };
    },

    async setMergeMethod({ project, method }) {
      if (method !== null && !METHODS.includes(method)) throw invalid("Unknown merge method.");
      if (project !== undefined) await changeProjectSettings(connection, project, { pullRequestMergeMethod: method ?? undefined });
      else await connection.call(WS_METHODS.serverUpdateSettings, { patch: { pullRequestMergeMethod: method } });
    },
  };
}
