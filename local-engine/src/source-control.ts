/** The services that keep repositories: what is installed and signed in, a new repository for a chat folder, and the default merge method. */
import { repositoryFolder } from "./chat-folder.ts";
import type { Context } from "./context.ts";
import { inOrder } from "./in-order.ts";
import { changeProjectSettings, projectSettings } from "./project-settings.ts";
import {
  accountRuleChange,
  hostAccountSettings,
  hostAccountsUpdate,
  hostTokenCredential,
  id,
  isCredentialSet,
  isSecretReference,
  newOverrideAccount,
  Option,
  readHostCredentialSettings,
  sourceControlClients,
  sourceControlCredentials,
  WS_METHODS,
  type RpcInput,
  type RpcSuccess,
} from "./t3.ts";
import { LocalChatError, type AppSignInFailure, type AppSignInState, type HostLogin, type PullMergeMethod, type SourceControlApi } from "./types.ts";

type Settings = RpcSuccess<typeof WS_METHODS.serverGetSettings>;
type Kind = RpcInput<typeof WS_METHODS.sourceControlPublishHost>["provider"];
const METHODS: readonly PullMergeMethod[] = ["merge", "squash", "rebase", "fast-forward"];
/** The services whose programs can hold more than one account. */
const CHOOSES_ACCOUNT = ["github", "tanstack-source"];
const HOST = /^[a-z0-9.-]{1,253}(?::\d{1,5})?$/;
const OWNER = /^[^/\s]+$/;
const NAME = /^[^/\s]+(?:\/[^/\s]+)+$/;
const MAX_SECRET = 16_384;
const APP_FAILURES: readonly string[] = ["not-started", "cancelled", "denied", "expired"] satisfies AppSignInFailure[];
/** The repository that a person can give a star. The page cannot name another one. */
const SKYNET = { provider: id<Kind>("github"), host: "github.com", repository: "Skynet-ml/skynet" };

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

/** What the settings keep for the sign-in to a service. It holds no secret. */
function toLogin(settings: Settings, kind: string, appReady: boolean): HostLogin | null {
  const definition = sourceControlClients.find(kind);
  if (!definition || (!definition.credentials && !definition.settings)) return null;
  const { credentials } = definition;
  const app = appReady ? credentials?.appSignIn : undefined;
  return {
    fields: sourceControlCredentials(settings, definition).map((field) => ({
      key: field.id,
      secret: field.secret,
      saved: isCredentialSet(field),
      text: field.secret || typeof field.saved !== "string" ? null : field.saved,
      reference: isSecretReference(field.saved) ? { provider: field.saved.provider, reference: field.saved.reference } : null,
    })),
    perHost: credentials ? { defaultHost: definition.publicHost ?? "", variable: credentials.tokenEnvVar, program: credentials.cliName, newTokenUrl: credentials.newTokenUrl("{host}") } : null,
    app: app ? { host: app.hosts[0]!, signedIn: Boolean(readHostCredentialSettings(settings, kind).signIns[app.hosts[0]!]) } : null,
  };
}

export function createSourceControl(context: Context): SourceControlApi {
  const { connection, shell } = context;
  /** T3 answers `wait` only at the end of a sign-in, so the last answer stays here and a page can ask at any time. */
  const signIns = new Map<string, AppSignInState>();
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
        hosts: sourceControlProviders.map(({ auth, appSignIn, ...provider }) => {
          const host = Option.getOrNull(auth.host);
          const account = Option.getOrNull(auth.account);
          const one = account !== null ? [{ host: host ?? "", account, active: true }] : [];
          const definition = CHOOSES_ACCOUNT.includes(provider.kind) ? sourceControlClients.find(provider.kind) : undefined;
          const saved = readHostCredentialSettings(settings, provider.kind).hosts;
          return {
            ...toTool(provider),
            login: toLogin(settings, provider.kind, appSignIn === true),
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

    async saveLogin({ kind, field, value }) {
      const definition = sourceControlClients.find(toKind(kind));
      if (value !== null && !isSecretReference(value) && (typeof value !== "string" || !value.trim() || value.length > MAX_SECRET)) throw invalid("The value is a text.");
      await ordered(async () => {
        const settings = await connection.call(WS_METHODS.serverGetSettings, {});
        const saved = definition?.credentials
          ? hostTokenCredential(settings, definition, toHost(kind, field)[1])
          : definition && sourceControlCredentials(settings, definition).find((each) => each.id === field);
        if (!saved || (!saved.secret && isSecretReference(value))) throw invalid("This service has no such field.");
        await connection.call(WS_METHODS.serverUpdateSettings, { patch: saved.patch(typeof value === "string" ? value.trim() : (value ?? ""))(settings) });
      });
    },

    async startAppSignIn({ kind, host }) {
      const [provider, name] = toHost(kind, host);
      const input = { provider, host: name };
      const { userCode, verificationUri, expiresAt } = await connection.call(WS_METHODS.sourceControlSignInStart, input);
      const waiting: AppSignInState = { status: "waiting" };
      const key = `${provider} ${name}`;
      signIns.set(key, waiting);
      const settle = (state: AppSignInState) => {
        // A newer start owns the state by now.
        if (signIns.get(key) === waiting) signIns.set(key, state);
      };
      connection.call(WS_METHODS.sourceControlSignInWait, input).then(
        () => settle({ status: "done" }),
        (error: LocalChatError) => {
          const reason = (error.cause as { readonly reason?: string } | undefined)?.reason ?? "";
          settle({ status: "failed", reason: APP_FAILURES.includes(reason) ? (reason as AppSignInFailure) : "failed" });
        },
      );
      return { code: userCode, url: verificationUri, expiresAt };
    },

    async appSignInState({ kind, host }) {
      return signIns.get(toHost(kind, host).join(" ")) ?? { status: "failed", reason: "not-started" };
    },

    async cancelAppSignIn({ kind, host }) {
      const [provider, name] = toHost(kind, host);
      await connection.call(WS_METHODS.sourceControlSignInCancel, { provider, host: name });
    },

    async appSignOut({ kind, host }) {
      const [provider, name] = toHost(kind, host);
      await ordered(async () => {
        const { signIns: saved } = readHostCredentialSettings(await connection.call(WS_METHODS.serverGetSettings, {}), provider);
        // All hosts go back: T3 replaces the map, and the marker of a hidden session keeps that session.
        await connection.call(WS_METHODS.serverUpdateSettings, { patch: { sourceControlHosts: { [provider]: { signIns: { ...saved, [name]: "" } } } } });
      });
    },

    async appAccess({ kind, host, repository }) {
      const [provider, name] = toHost(kind, host);
      if (typeof repository !== "string" || !NAME.test(repository)) throw invalid('The repository is "owner/name".');
      return (await connection.call(WS_METHODS.sourceControlAppAccess, { provider, host: name, repository })).status;
    },

    starred: () => connection.call(WS_METHODS.sourceControlStarred, SKYNET),
    star: () => connection.call(WS_METHODS.sourceControlStar, SKYNET),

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
