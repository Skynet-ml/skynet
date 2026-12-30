/** The trackers that are not a Git host (Linear, Jira): the account of each, and the folders that take issues from them. */
import type { Context } from "./context.ts";
import { WS_METHODS, type RpcInput, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type IssueTrackersApi } from "./types.ts";

type T3List = RpcSuccess<typeof WS_METHODS.issueTrackersList>;
type T3Account = T3List["trackers"][number];
type T3Binding = T3List["bindings"][keyof T3List["bindings"]];
type T3Connect = RpcInput<typeof WS_METHODS.issueTrackersConnect>;
type T3Bind = RpcInput<typeof WS_METHODS.issueTrackersBindProject>;

const scopesOf = (binding: T3Binding): readonly string[] => [binding.scope, ...(binding.additionalScopes ?? [])];
const bindingsOf = (list: T3List): Readonly<Record<string, T3Binding | undefined>> => ({ ...list.bindings, ...list.accountBindings });

const toAccount = (account: T3Account) => ({
  tracker: account.tracker,
  accountId: account.accountId ?? null,
  name: account.displayName,
  keyUrl: account.credential.helpUrl,
  fields: (account.credential.fields ?? []).map(({ key, placeholder }) => ({ key, example: placeholder ?? "", value: account.fields?.[key] ?? "" })),
  connected: account.connected,
  person: account.account,
  scopes: account.scopes.map(({ key, name }) => ({ key, name })),
});

/** Keeps only the reason: the text and the cause of the tracker can repeat what the user typed. */
function toFailure(error: unknown): LocalChatError {
  if (!(error instanceof LocalChatError) || error.code !== "refused") return error as LocalChatError;
  const { reason, detail } = (error.cause ?? {}) as { readonly reason?: string; readonly detail?: string };
  const why = reason === "rejected" ? "rejected" : detail?.includes("already connected") ? "duplicate" : "failed";
  return new LocalChatError("refused", "The tracker did not accept this change.", { reason: why });
}

export function createIssueTrackers({ connection, shell }: Context): IssueTrackersApi {
  const connect = async (input: object) => {
    await connection.call(WS_METHODS.issueTrackersConnect, input as T3Connect).catch((error: unknown) => {
      throw toFailure(error);
    });
  };

  return {
    async list() {
      await shell.ready();
      const list = await connection.call(WS_METHODS.issueTrackersList, {});
      const bindings = bindingsOf(list);
      // An added account shows after the first account of its tracker.
      const accounts = list.trackers.flatMap((first) => [first, ...(list.accounts ?? []).filter((account) => account.tracker === first.tracker)]);
      return {
        accounts: accounts.map(toAccount),
        folders: shell.folders().map((folder) => {
          const binding = bindings[folder.id];
          return { ...folder, bound: binding ? { tracker: binding.tracker, accountId: binding.accountId ?? null, scopes: scopesOf(binding) } : null };
        }),
      };
    },

    connect: ({ tracker, accountId, add, key, fields }) =>
      connect({ tracker, token: key, ...(accountId ? { accountId } : {}), ...(add ? { addAccount: true } : {}), ...(fields ? { fields } : {}) }),

    disconnect: ({ tracker, accountId }) => connect({ tracker, token: null, ...(accountId ? { accountId } : {}) }),

    async bind({ folder, tracker, accountId, scopes }) {
      const bound = bindingsOf(await connection.call(WS_METHODS.issueTrackersList, {}))[folder];
      const now = bound && bound.tracker === tracker && bound.accountId === accountId ? scopesOf(bound) : [];
      // The first scope takes the new issues of agents, so a change of the others must not move it.
      const kept = now.filter((scope) => scopes.includes(scope));
      const [scope, ...additionalScopes] = [...kept, ...scopes.filter((key) => !kept.includes(key))];
      const account = accountId ? { accountId } : {};
      const binding = scope === undefined ? null : { tracker, ...account, scope, ...(additionalScopes.length > 0 ? { additionalScopes } : {}) };
      const input = { projectId: folder, binding, ...(binding ? {} : account) };
      await connection.call(WS_METHODS.issueTrackersBindProject, input as unknown as T3Bind).catch((error: unknown) => {
        throw toFailure(error);
      });
    },
  };
}
