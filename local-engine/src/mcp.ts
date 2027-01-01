/**
 * Skynet's own tools for one chat: a disabled MCP server in T3's settings, switched on for that chat only. The user's
 * servers come through it too. The servers in a CLI's own config are only reported and signed in here.
 */
import { createHash } from "node:crypto";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { inOrder } from "./in-order.ts";
import { overrideOf } from "./project-settings.ts";
import { projectFor } from "./project.ts";
import {
  WS_METHODS, canSetMcpStartup, draftOf, draftProblem, id, initialDraft, isAgentMcpServerInT3, isAgentMcpServerOff, isT3McpServer, saveServerDraft, siblingServers, suggestMcpServerName, takenServerNames,
  type McpServerDraft, type McpServerFormMode,
} from "./t3.ts";
import { LocalChatError, type ChatToolServer, type EngineMcpServer, type EngineMcpServerRef, type EngineMcpSetup, type McpApi, type McpSignInTarget, type ToolApproval, type Unsubscribe } from "./types.ts";

/** T3 allows `[a-z][a-z0-9_-]*`, 48 characters at most, so the chat id is hashed. */
export const serverName = (chatId: string) => `${OWN_PREFIX}${createHash("sha256").update(chatId).digest("hex").slice(0, 16)}`;

export const OWN_PREFIX = "skynet-";
/**
 * T3 has no call that only asks. "Complete" first looks whether the browser already finished, and then refuses this
 * address before it gives anything to the CLI.
 */
const NO_CALLBACK = "http://";

const wire = ({ chatId, providerThreadId, server }: McpSignInTarget) => ({
  threadId: id<never>(chatId), providerThreadId: id<never>(providerThreadId), server,
});

const MAX_NAME = 200;

/** A page may load only the picture itself, never an address that a server names. */
const isPicture = (icon: string | null | undefined): icon is string => icon?.startsWith("data:image/") ?? false;

const SIGN_IN = { "signed-in": "signed_in", "signed-out": "signed_out", "no-sign-in": "none", unreachable: "unreachable" } as const;

/** The result that T3's form reads for a call that worked. A call that fails throws. */
const DONE = { _tag: "Success", value: undefined } as never;

const setupOf = ({ kind, command, args, url, variables, oauth }: McpServerDraft): EngineMcpSetup => ({
  kind: kind === "stdio" ? "command" : "address",
  command,
  args: args.map(({ value }) => value),
  address: url,
  values: variables.map(({ name, value, sensitive, savedAs }) => ({ name, value, secret: sensitive, ...(savedAs === undefined ? {} : { savedAs }) })),
  client: oauth.manual
    ? { id: oauth.clientId, secret: oauth.clientSecret, secretSaved: oauth.secretSaved, issuer: oauth.issuer, tokenAddress: oauth.tokenEndpoint }
    : null,
});

/** The setup of the user in T3's form. The place of a value is its id, so a problem names the row. */
const draftFrom = (opened: McpServerDraft, name: string, { kind, command, args, address, values, client }: EngineMcpSetup): McpServerDraft => ({
  ...opened,
  name,
  kind: kind === "command" ? "stdio" : "http",
  command,
  args: args.map((value, index) => ({ id: String(index), value })),
  url: address,
  variables: values.map(({ name, value, secret, savedAs }, index) => ({ id: index, name, value, sensitive: secret, ...(savedAs === undefined ? {} : { savedAs }) })),
  oauth: {
    manual: client !== null, clientId: client?.id ?? "", clientSecret: client?.secret ?? "", secretSaved: client?.secretSaved ?? false,
    issuer: client?.issuer ?? "", tokenEndpoint: client?.tokenAddress ?? "",
  },
});

export function createMcp(context: Context): McpApi {
  const { connection, shell } = context;
  const ordered = inOrder();
  const settings = () => connection.call(WS_METHODS.serverGetSettings, {});

  function projectOf(folder: string | null): string | undefined {
    if (folder === null) return undefined;
    const project = shell.projectIdForFolder(folder);
    if (project === undefined) throw new LocalChatError("not_found", "The engine does not know this folder.");
    return project;
  }
  async function place({ name, folder }: EngineMcpServerRef) {
    if (name.startsWith(OWN_PREFIX)) throw new LocalChatError("invalid", "This server belongs to Skynet.");
    await shell.ready();
    const project = projectOf(folder);
    return { server: id<never>(name), ...(project === undefined ? {} : { projectId: id<never>(project) }) };
  }

  /** The stored settings of a server, for every folder or for one project. */
  async function configOf(name: string, projectId: string | undefined) {
    const now = await settings();
    const config = projectId === undefined ? now.mcpServers[id<never>(name)] : overrideOf(now, projectId).mcpServers?.[id<never>(name)];
    if (!config) throw new LocalChatError("not_found", "The engine does not have this server.");
    return config;
  }

  async function servers(): Promise<readonly EngineMcpServer[]> {
    await shell.ready();
    const now = await settings();
    // Only a folder with a server of its own needs a question. The others only switch a general one.
    const folders = Object.entries(now.projectSettingsOverrides).flatMap(([project, own]) => {
      const folder = shell.folderPath(project);
      return folder && Object.values(own?.mcpServers ?? {}).some((server) => server.transport) ? [{ project, folder }] : [];
    });
    const lists = await Promise.all([null, ...folders].map(async (at) => {
      const list = await connection.call(WS_METHODS.mcpGatewayServers, at ? { projectId: id<never>(at.project) } : {});
      const configs: Readonly<Record<string, { readonly enabled: boolean } | undefined>> = at ? (overrideOf(now, at.project).mcpServers ?? {}) : now.mcpServers;
      return list.servers.flatMap((server): EngineMcpServer[] => {
        const config = configs[server.name];
        if (!config || server.name.startsWith(OWN_PREFIX)) return [];
        const switched = at ? [] : Object.entries(now.projectSettingsOverrides).flatMap(([project, own]) => {
          const override = own?.mcpServers?.[server.name];
          const folder = shell.folderPath(project);
          return folder && override && !override.transport ? [{ folder, on: override.enabled }] : [];
        });
        return [{
          name: server.name, folder: at?.folder ?? null, address: server.summary, on: config.enabled, signIn: SIGN_IN[server.signIn],
          canSignIn: server.signIn === "signed-out" && server.unavailable === undefined,
          ...(switched.length ? { folders: switched } : {}),
          ...(isPicture(server.icon) ? { icon: server.icon } : {}),
        }];
      });
    }));
    return lists.flat();
  }

  /** T3's form for a saved server, on the settings of now. */
  async function formOf({ name, folder }: EngineMcpServerRef) {
    const { projectId } = await place({ name, folder });
    const { settings, managedPolicy } = await connection.call(WS_METHODS.serverGetConfig, {});
    const configs = projectId === undefined ? settings.mcpServers : overrideOf(settings, projectId).mcpServers;
    const config = configs?.[id<never>(name)];
    if (!config?.transport) throw new LocalChatError("not_found", "The engine does not have this server.");
    const mode: McpServerFormMode = { kind: "edit", name, config: { ...config, transport: config.transport }, projectId };
    return { mode, settings, canSetStart: canSetMcpStartup(managedPolicy), draft: initialDraft(mode, settings) };
  }

  const readApprovals = async (): Promise<readonly ToolApproval[]> => {
    const { settings, providers } = await connection.call(WS_METHODS.serverGetConfig, {});
    return settings.codexMcpToolApprovals.map(({ projectId, instanceId, server, tool }) => ({
      project: projectId, account: instanceId, server, tool,
      folder: shell.folderPath(projectId),
      accountName: providers.find((provider) => provider.instanceId === instanceId)?.displayName ?? null,
    }));
  };
  const write = (name: string, server: ChatToolServer | null) =>
    connection.call(WS_METHODS.serverUpdateSettings, {
      patch: {
        mcpServers: {
          [name]: server && {
            enabled: false,
            transport: {
              type: "http",
              url: server.url,
              headers: [{ name: id("Authorization"), value: `Bearer ${server.token}`, sensitive: true }],
            },
          },
        },
      },
    });
  return {
    serverName,
    async register(chatId, server) {
      const name = serverName(chatId);
      await write(name, server);
      return name;
    },
    async unregister(chatId) {
      await write(serverName(chatId), null);
    },
    async failures() {
      const { providers } = await connection.call(WS_METHODS.serverGetConfig, {});
      return providers.flatMap((provider) =>
        (provider.mcpStartupFailures ?? [])
          .filter(({ name }) => !name.startsWith(OWN_PREFIX))
          .map(({ name, signIn }) => ({
            account: provider.instanceId,
            driver: provider.driver,
            server: name,
            signIn: signIn ? { chatId: signIn.threadId, providerThreadId: signIn.providerThreadId, server: name } : null,
          })),
      );
    },
    async signIn(target) {
      const { authorizationUrl } = await connection.call(WS_METHODS.providerMcpSignInStart, wire(target));
      return { url: authorizationUrl };
    },
    async signInFinished(target) {
      try {
        await connection.call(WS_METHODS.providerMcpSignInComplete, { ...wire(target), callbackUrl: NO_CALLBACK });
        return true;
      } catch (error) {
        if (error instanceof LocalChatError && error.t3Tag === "ProviderMcpSignInError") return false;
        throw error;
      }
    },
    servers,
    setServer: ({ name, folder, on }) => ordered(async () => {
      const { projectId } = await place({ name, folder });
      // T3 reads a hidden value (`valueRedacted`) as "keep the stored one".
      const server = { ...(await configOf(name, projectId)), enabled: on };
      await connection.call(WS_METHODS.serverUpdateSettings, {
        patch: projectId === undefined ? { mcpServers: { [name]: server as never } } : { setProjectMcpServer: { projectId, name: id<never>(name), server } },
      });
      return servers();
    }),
    setServerInFolder: ({ name, folder, on }) => ordered(async () => {
      await place({ name, folder: null });
      await configOf(name, undefined);
      const projectId = id<never>(await projectFor(context, folder));
      const override = overrideOf(await settings(), projectId).mcpServers?.[id<never>(name)];
      if (override?.transport) throw new LocalChatError("invalid", "The folder has its own server with this name.");
      if (on !== null) await connection.call(WS_METHODS.serverUpdateSettings, { patch: { setProjectMcpServer: { projectId, name: id<never>(name), server: { ...override, enabled: on } } } });
      else if (override) await connection.call(WS_METHODS.serverUpdateSettings, { patch: { removeProjectMcpServer: { projectId, name: id<never>(name) } } });
      return servers();
    }),
    async startServerSignIn(server) {
      const { authorizationUrl } = await connection.call(WS_METHODS.mcpGatewaySignInStart, await place(server));
      return { url: authorizationUrl };
    },
    async finishServerSignIn({ callbackUrl, ...server }) {
      await connection.call(WS_METHODS.mcpGatewaySignInComplete, { ...(await place(server)), callbackUrl: callbackUrl.trim() });
    },
    async signOutServer(server) {
      await connection.call(WS_METHODS.mcpGatewaySignOut, await place(server));
    },
    removeServer: ({ name, folder }) => ordered(async () => {
      const { server, projectId } = await place({ name, folder });
      const { transport } = await configOf(name, projectId);
      if (transport?.type === "http") await connection.call(WS_METHODS.mcpGatewaySignOut, { server, removingFrom: projectId ?? null });
      await connection.call(WS_METHODS.serverUpdateSettings, {
        patch: projectId === undefined ? { mcpServers: { [name]: null } } : { removeProjectMcpServer: { projectId, name: server } },
      });
      return servers();
    }),
    async serverSetup(server) {
      const { draft, canSetStart } = await formOf(server);
      return { ...setupOf(draft), startsWithChat: draft.eager, canSetStart };
    },
    saveServer: ({ name, folder, isNew, on = true, setup }) => ordered(async () => {
      const wrong = (reason: string) => new LocalChatError("invalid", "The server is not valid.", { reason });
      if (isNew && folder !== null) throw new LocalChatError("invalid", "A new server is for every folder.");
      if (isNew && name.trim().startsWith(OWN_PREFIX)) throw wrong("name:invalid");
      const { settings: now, managedPolicy } = await connection.call(WS_METHODS.serverGetConfig, {});
      const form = isNew ? { mode: { kind: "add" } as const, settings: now, canSetStart: canSetMcpStartup(managedPolicy), draft: draftOf("") } : await formOf({ name, folder });
      const { startsWithChat } = setup;
      const draft: McpServerDraft = {
        ...draftFrom(form.draft, name, setup),
        // T3 writes the start only when it differs from the one that opened, so a missing one must not differ.
        eager: startsWithChat ?? form.draft.eager,
        openedEager: startsWithChat === undefined ? form.draft.eager : !startsWithChat,
      };
      const problem = draftProblem(draft, takenServerNames(form.mode, Object.keys(siblingServers(form.settings, form.mode))));
      if (problem) throw wrong(problem.field === "variable" ? `variable:${problem.reason}:${problem.id}` : `${problem.field}:${problem.reason}`);
      let latest = form.settings;
      const { result } = await saveServerDraft(form.mode, draft, {
        canSetStartup: form.canSetStart,
        hasServer: (server) => Object.hasOwn(siblingServers(latest, form.mode), server),
        async signOut(input) {
          await connection.call(WS_METHODS.mcpGatewaySignOut, input);
          latest = await settings();
          return DONE;
        },
        async save(patch) {
          const added = isNew && patch.mcpServers?.[id<never>(name.trim())];
          await connection.call(WS_METHODS.serverUpdateSettings, { patch: added && !on ? { ...patch, mcpServers: { [name.trim()]: { ...added, enabled: false } } } : patch });
          return DONE;
        },
      });
      if (result === null) throw new LocalChatError("not_found", "The engine does not have this server.");
      return servers();
    }),
    async serverIcons() {
      const { icons } = await connection.call(WS_METHODS.mcpServerIcons, {});
      return Object.fromEntries(Object.entries(icons).filter(([, icon]) => isPicture(icon)));
    },
    async foundServers() {
      const { servers: found } = await connection.call(WS_METHODS.toolsAgentMcpServers, {});
      const { mcpServers } = await settings();
      const taken = new Set(Object.keys(mcpServers));
      return found.map((server) => ({
        name: server.name,
        newName: suggestMcpServerName(server.name, taken),
        state: !server.transport ? "unsupported" : isAgentMcpServerInT3(server, mcpServers) ? "added" : "new",
        on: server.sources.some(({ disabled }) => disabled !== true),
        dropped: server.dropped,
        sources: server.sources.map(({ agent, file, project }) => ({ cli: agent, file, folder: project ?? null })),
        setup: server.transport ? setupOf(draftOf("", server.transport)) : null,
      }));
    },
    async agentServersOff() {
      return (await settings()).disabledAgentMcpServers;
    },
    async setAgentServer(name, on) {
      if (!name.trim() || name.length > MAX_NAME || /\p{Cc}/u.test(name)) throw new LocalChatError("invalid", "The server name is not valid.");
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { setAgentMcpServerOff: { name, off: !on } } });
      const off = (await settings()).disabledAgentMcpServers;
      if (off.includes(name) === on) throw new LocalChatError("refused", "A rule of this computer sets the servers.");
      return off;
    },
    async signInChoice(name) {
      const current = await settings();
      if (isAgentMcpServerOff(current, name)) return "off";
      // As T3's web `McpSignInAction`: a Codex setting splits a name at each dot, so such a server cannot be turned off.
      if (!isT3McpServer(current, name) && !name.includes(".")) return "turn_off";
      return current.dismissedMcpSignIns.includes(name) ? "dismissed" : "dismiss";
    },
    async dismissSignIn(name) {
      if (!name.trim() || name.length > MAX_NAME || /\p{Cc}/u.test(name)) throw new LocalChatError("invalid", "The server name is not valid.");
      const { dismissedMcpSignIns: dismissed } = await settings();
      if (dismissed.includes(name)) return;
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { dismissedMcpSignIns: [...dismissed, name] } });
      if (!(await settings()).dismissedMcpSignIns.includes(name)) throw new LocalChatError("refused", "A rule of this computer sets the servers.");
    },
    approvals: readApprovals,
    async revokeApprovals(approvals) {
      await connection.call(WS_METHODS.serverUpdateSettings, {
        patch: {
          revokeCodexMcpToolApprovals: approvals.map(({ project, account, server, tool }) => ({
            projectId: id<never>(project), instanceId: id<never>(account), server, tool,
          })),
        },
      });
      return readApprovals();
    },
  };
}

/**
 * A chat that an agent starts with T3's own tools gets a copy of its parent's switches, so also the parent's Skynet
 * tools. T3 refuses a change while the chat works, so this takes effect after its first turn, not before it.
 */
export function detachInheritedTools({ connection, shell }: Context): Unsubscribe {
  const busy = new Set<string>();
  return shell.onChange(() => {
    for (const thread of shell.threads()) {
      const servers = Object.entries(thread.toolOverrides?.mcpServers ?? {});
      const own = servers.filter(([name]) => !name.startsWith(OWN_PREFIX) || name === serverName(thread.id));
      if (thread.createdBy !== "agent" || thread.activeRunId !== null || own.length === servers.length || busy.has(thread.id)) continue;
      busy.add(thread.id);
      connection
        .command({
          type: "thread.tool-overrides.set",
          commandId: newCommandId(),
          threadId: thread.id,
          toolOverrides: { ...thread.toolOverrides, mcpServers: Object.fromEntries(own) },
        })
        .catch((error: LocalChatError) => {
          // Work that still waits in the chat. The next change of the chat list tries again.
          if (error.code !== "refused" && error.code !== "disconnected") console.warn(`T3 kept the inherited tools of a chat: ${error.message}`);
        })
        .finally(() => busy.delete(thread.id));
    }
  }, () => {});
}
