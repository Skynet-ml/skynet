/** Create, list and manage chats. */
import { createProjectMove } from "./chat-folder.ts";
import type { Context } from "./context.ts";
import { createNativeWork, readFamily } from "./family.ts";
import { FrameBuilder } from "./frames.ts";
import { newCommandId, origin, requirePermissionMode, toModelSelection } from "./ids.ts";
import { hasSkynetText, searchOwnText } from "./message-search.ts";
import type { PendingImports } from "./pending-imports.ts";
import { projectFor } from "./project.ts";
import { addEarlierPage, readDetails, toChatView, toMessages, type LoadedState } from "./snapshot.ts";
import {
  DateTime,
  ORCHESTRATION,
  WS_METHODS,
  applyThreadStreamItem,
  id,
  initialThreadStreamState,
  resolveLatestMergeBackRun,
  resolveMergeBackTargetThreadId,
  topOfPinnedRunOrderKey,
  type T3Projection,
} from "./t3.ts";
import { LocalChatError, type ChatSnapshot, type CreateChatInput, type McpApi, type ThreadsApi, type Workspace } from "./types.ts";

/** A fetch and a checkout of a large repository take time. */
const WORKTREE_TIMEOUT_MS = 10 * 60_000;

/** T3 stops the CLI itself before this. */
const TITLE_TIMEOUT_MS = 4 * 60_000;

/** How many chats a search reads at a time. */
const SEARCH_READS = 8;

/** T3 gives no session list for these CLIs, so it cannot tell if a session exists. */
const UNLISTED_DRIVERS: ReadonlySet<string> = new Set(["claudeAgent", "codex"]);

/** Moves a chat with no messages into its own new worktree, as T3's client does for a first message. */
export async function moveToNewWorktree({ connection, shell }: Context, chatId: string, workspace: Extract<Workspace, { type: "new-worktree" }>): Promise<void> {
  const thread = shell.thread(chatId);
  const before = thread.worktreePath;
  await connection.call(ORCHESTRATION.launchThread, {
    commandId: newCommandId(),
    threadId: thread.id,
    reuseExistingThread: true,
    projectId: thread.projectId,
    title: thread.title,
    modelSelection: thread.modelSelection,
    runtimeMode: thread.runtimeMode,
    interactionMode: thread.interactionMode,
    workspaceStrategy: {
      type: "worktree",
      baseRef: id(workspace.baseRef),
      ...(workspace.branch ? { branch: id(workspace.branch) } : {}),
      ...(workspace.fromOrigin === undefined ? {} : { startFromOrigin: workspace.fromOrigin }),
      ...(workspace.repositories ? { repositories: workspace.repositories.map((path) => ({ path: id(path) })) } : {}),
    },
  });
  let stop = () => {};
  const wait = new AbortController();
  const failed = new Promise<never>((_, reject) => {
    stop = connection.subscribe(
      WS_METHODS.subscribeWorktreeSetup,
      () => ({ threadId: thread.id }),
      (setup) => {
        if (setup?.phase === "failed" || setup?.phase === "cancelled") {
          reject(new LocalChatError("refused", setup.error ?? `The worktree setup ${setup.phase}.`));
        }
      },
      reject,
    );
  });
  try {
    const moved = () => {
      const path = shell.summaries().find((chat) => chat.id === chatId)?.worktreePath;
      return path && path !== before ? true : undefined;
    };
    await Promise.race([shell.until(moved, WORKTREE_TIMEOUT_MS, wait.signal), failed]);
  } finally {
    stop();
    wait.abort(); // A setup that failed must not leave this wait open.
  }
}

export function createThreads(context: Context, mcp: McpApi, pending?: PendingImports): ThreadsApi {
  const { connection, shell } = context;
  /** How many older pages the UI loaded for each chat. */
  const loadedPages = new Map<string, number>();

  const summary = (chatId: string) => {
    const thread = shell.thread(chatId);
    return shell.summary(thread);
  };
  const find = (chatId: string) => shell.summaries().find((chat) => chat.id === chatId);

  async function requireNew(chatId: string): Promise<void> {
    await shell.ready();
    if (find(chatId)) throw new LocalChatError("invalid", `The chat ${chatId} already exists.`);
  }

  async function requireChat(chatId: string) {
    await shell.ready();
    return shell.thread(chatId);
  }

  /** `opened` is what tells later that Skynet gave T3 a read mark. T3 never moves a mark back. */
  async function visit(chatId: string, time: number): Promise<void> {
    await connection.command({ type: "thread.visit", commandId: newCommandId(), threadId: id(chatId), visitedAt: new Date(time).toISOString() as never, opened: true });
    await shell.until(() => {
      const { opens, lastVisitedAt } = shell.thread(chatId);
      return opens && lastVisitedAt && DateTime.toEpochMillis(lastVisitedAt) >= time ? true : undefined;
    });
  }

  /** The preview of a chat whose best match is in a user's message, or null when only Skynet's text matches. */
  async function ownMatch(match: { threadId: string; messageId?: string | undefined; snippet: string }, query: string): Promise<string | null> {
    try {
      const { messages } = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(match.threadId), fields: ["messages"] });
      const matched = messages.find((message) => message.id === match.messageId);
      return matched && !hasSkynetText(matched.text) ? match.snippet : searchOwnText(messages, query);
    } catch {
      // The chat stays in the list. Its preview could show Skynet's text.
      return "";
    }
  }

  /** T3's current state of one chat, with a window of the newest turns. */
  async function readState(chatId: string): Promise<LoadedState> {
    await requireChat(chatId);
    let stop = () => {};
    try {
      return await new Promise<LoadedState>((resolve, reject) => {
        stop = connection.subscribe(
          ORCHESTRATION.subscribeThread,
          () => ({ threadId: id<T3Projection["thread"]["id"]>(chatId), acceptBoundedSnapshot: true }),
          (item) => {
            const state = applyThreadStreamItem(initialThreadStreamState, item);
            if (state.projection) resolve({ ...state, projection: state.projection });
          },
          reject,
        );
      });
    } finally {
      stop();
    }
  }

  async function open(chatId: string, pages: number, older = false): Promise<ChatSnapshot> {
    let state = await readState(chatId);
    for (let page = 0; page < pages && state.historyCursor !== null; page++) {
      state = await addEarlierPage(connection, state);
    }
    if (older) {
      // One long turn fills several pages, and a page with only its steps adds no message.
      const count = () => toMessages(state.projection, new FrameBuilder()).length;
      const before = count();
      do {
        state = await addEarlierPage(connection, state);
        pages += 1;
      } while (state.historyCursor !== null && count() <= before);
    }
    loadedPages.set(chatId, pages);
    const builder = new FrameBuilder();
    const messages = toMessages(state.projection, builder, await readDetails(connection, state.projection, builder));
    return { ...toChatView(context, state), messages };
  }

  /** T3 runs a "new worktree" chat in the plain folder when there is no git repository, and says nothing. */
  async function requireRepository(workspace: Workspace, folder: string): Promise<void> {
    if (workspace.type !== "new-worktree") return;
    const { isRepo } = await connection.call(WS_METHODS.vcsListRefs, { cwd: folder, limit: 1 });
    if (!isRepo) throw new LocalChatError("invalid", `${folder} is not a git repository, so it cannot have a worktree.`);
  }

  /**
   * The old CLI session for a new chat. T3 stores any id without a check, and a second chat of one
   * session silently takes it from the first chat. So all checks happen here, before the chat exists.
   */
  async function sessionToResume(input: CreateChatInput, workspace: Workspace, projectId: string) {
    const sessionId = input.resume?.sessionId.trim();
    if (!sessionId) throw new LocalChatError("invalid", "The id of the old session is empty.");
    if (workspace.type === "new-worktree") throw new LocalChatError("invalid", "An old session continues in its own folder, not in a new worktree.");
    const { account } = input.model;
    const { providers } = await connection.call(WS_METHODS.serverGetConfig, {});
    const provider = providers.find((entry) => entry.instanceId === account);
    if (!provider) throw new LocalChatError("not_found", `There is no account ${account}.`);
    const { driver, instanceId } = provider;
    let owner: string | null | undefined;
    if (provider.nativeSessions?.canList) {
      let session;
      let cursor: string | undefined;
      do {
        const page = await connection.call(WS_METHODS.serverListAcpRegistrySessions, { instanceId, projectId: id(projectId), ...(cursor ? { cursor: id(cursor) } : {}) });
        session = page.sessions.find((entry) => entry.sessionId === sessionId);
        cursor = page.longNextCursor ?? page.nextCursor ?? undefined;
      } while (!session && cursor);
      if (!session) throw new LocalChatError("not_found", `The account ${account} has no session ${sessionId} for this folder.`);
      const folder = workspace.type === "existing-worktree" ? workspace.path : input.folder;
      if (session.cwd !== folder) throw new LocalChatError("invalid", `The session ${sessionId} belongs to the folder ${session.cwd}.`);
      owner = session.importedThreadId;
    } else if (UNLISTED_DRIVERS.has(driver)) {
      for (const chat of shell.summaries()) {
        if (shell.thread(chat.id).projectId !== projectId) continue;
        const { providerThreads } = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chat.id) });
        if (providerThreads.some((entry) => entry.providerInstanceId === instanceId && entry.nativeThreadRef?.nativeId === sessionId)) owner = chat.id;
      }
    } else {
      throw new LocalChatError("unsupported", `T3 has no session list for the account ${account}, so it cannot check the session ${sessionId}.`);
    }
    if (owner) throw new LocalChatError("invalid", `The chat ${owner} already continues the session ${sessionId}.`);
    return {
      ref: { driver, nativeId: id<never>(sessionId), strength: "strong" as const },
      // T3's own import of a listed session sets this too.
      ...(provider.nativeSessions?.canList ? { metadata: { itemIdentityVersion: 2 as const } } : {}),
    };
  }

  /** Removes a chat that could not be completed. It throws only when the chat stays behind. */
  async function discard(chatId: string): Promise<void> {
    try {
      await connection.command({ type: "thread.delete", commandId: newCommandId(), threadId: id(chatId) });
      await shell.until(() => (find(chatId) ? undefined : true));
      await mcp.unregister(chatId);
    } catch (cause) {
      throw new LocalChatError("disconnected", `The chat ${chatId} is not complete and T3 did not remove it. Delete it; do not use it.`, { cause });
    }
  }

  return {
    async list() {
      await shell.ready();
      return shell.summaries();
    },

    async isGone(chatId) {
      await shell.ready();
      return shell.isGone(chatId);
    },

    watch(onChange, onError) {
      const send = () => onChange(shell.summaries());
      let stopped = false;
      void shell.ready().then(() => !stopped && send(), () => {});
      const stop = shell.onChange(send, onError);
      return () => {
        stopped = true;
        stop();
      };
    },

    async create(input: CreateChatInput) {
      const permissionMode = requirePermissionMode(input.permissionMode);
      const workspace = input.workspace ?? { type: "folder" };
      await requireNew(input.id);
      await requireRepository(workspace, input.folder);
      const projectId = await projectFor(context, input.folder);
      const importedNativeThread = input.resume && (await sessionToResume(input, workspace, projectId));
      const server = input.toolServer ? await mcp.register(input.id, input.toolServer) : undefined;
      try {
        // The chat exists before its worktree: `launchThread` cannot carry the tool switch.
        await connection.command({
          type: "thread.create",
          ...origin,
          commandId: newCommandId(),
          threadId: id(input.id),
          projectId: id(projectId),
          title: input.title,
          modelSelection: toModelSelection(input.model),
          runtimeMode: permissionMode,
          interactionMode: input.interactionMode ?? "default",
          branch: workspace.type === "existing-worktree" && workspace.branch ? id(workspace.branch) : null,
          worktreePath: workspace.type === "existing-worktree" ? workspace.path : null,
          ...(server ? { toolOverrides: { mcpServers: { [server]: true } } } : {}),
          ...(importedNativeThread ? { importedNativeThread } : {}),
        });
      } catch (error) {
        // A lost answer can hide a chat that exists, so only a clear refusal removes its tools.
        if (server && error instanceof LocalChatError && error.code === "refused") await mcp.unregister(input.id);
        throw error;
      }
      await shell.until(() => find(input.id));
      if (workspace.type === "new-worktree") {
        try {
          await moveToNewWorktree(context, input.id, workspace);
        } catch (error) {
          await discard(input.id);
          throw error;
        }
      }
      return summary(input.id);
    },

    get: (chatId) => open(chatId, 0),
    loadEarlier: (chatId) => open(chatId, loadedPages.get(chatId) ?? 0, true),

    async find(chatId, query) {
      await requireChat(chatId);
      const text = query.trim().slice(0, 200).trim();
      if (!text) return [];
      const entries = new Map<number, { entryId: string; end: number }>();
      let index = 0;
      let total = 1;
      // T3 names the places around one match, so each call asks for the first match that has no place yet.
      while (index < total) {
        const result = await connection.call(ORCHESTRATION.searchThread, { threadId: id<never>(chatId), query: text, index });
        total = result.totalMatches;
        for (const { entryId, startIndex, count } of result.navigation ?? []) entries.set(startIndex, { entryId, end: startIndex + count });
        const from = index;
        for (let entry = entries.get(index); entry && entry.end > index; entry = entries.get(index)) index = entry.end;
        if (index === from) break; // The chat changed during the search.
      }
      return [...new Set([...entries.values()].map(({ entryId }) => entryId))];
    },

    async rename(chatId, title) {
      await requireChat(chatId);
      if (!title.trim()) throw new LocalChatError("invalid", "A chat title cannot be empty.");
      await connection.command({ type: "thread.metadata.update", commandId: newCommandId(), threadId: id(chatId), title: title.trim() });
      await shell.until(() => (find(chatId)?.title === title.trim() ? true : undefined));
    },

    async regenerateTitle(chatId) {
      await requireChat(chatId);
      const commandId = newCommandId();
      await connection.command({ type: "thread.metadata.update", commandId, threadId: id(chatId), regenerateTitle: true });
      let seen = false;
      const { failed } = await shell.until(() => {
        const { titleRegeneration, lastTitleRegeneration } = shell.thread(chatId);
        if (lastTitleRegeneration?.requestId === commandId) return { failed: lastTitleRegeneration.status === "failed" };
        const working = titleRegeneration?.requestId === commandId;
        // A rename during the work ends it without a result.
        if (seen && !working) return { failed: false };
        seen = working;
        return undefined;
      }, TITLE_TIMEOUT_MS);
      if (failed) throw new LocalChatError("refused", "The CLI could not write a title.");
      return summary(chatId).title;
    },

    async setArchived(chatId, archived) {
      await requireChat(chatId);
      if (summary(chatId).archived === archived) return;
      await connection.command({ type: archived ? "thread.archive" : "thread.unarchive", commandId: newCommandId(), threadId: id(chatId) });
      await shell.until(() => (find(chatId)?.archived === archived ? true : undefined));
    },

    async setPinned(chatId, pinned) {
      await requireChat(chatId);
      if (summary(chatId).pinned === pinned) return;
      const target = { commandId: newCommandId(), threadId: id<never>(chatId) };
      // As in T3's own list, a newly pinned chat goes to the top.
      const orderKey = topOfPinnedRunOrderKey([...shell.threads()].map((thread) => thread.pinOrderKey));
      await connection.command(pinned ? { type: "thread.pin", ...target, ...(orderKey ? { orderKey } : {}) } : { type: "thread.unpin", ...target });
      await shell.until(() => (find(chatId)?.pinned === pinned ? true : undefined));
    },

    async markRead(chatId, at) {
      await requireChat(chatId);
      // T3's server runs on this computer, so the two clocks are one.
      const time = at === undefined ? Date.now() : Date.parse(at);
      if (Number.isNaN(time)) throw new LocalChatError("invalid", "The time of the read mark is not a time.");
      await visit(chatId, time);
    },

    async markUnread(chatId) {
      await requireChat(chatId);
      const { opens, lastVisitedAt, createdAt } = shell.thread(chatId);
      // Without this first mark, a later copy of an old read mark could take the unread mark away.
      if (!opens) await visit(chatId, DateTime.toEpochMillis(lastVisitedAt ?? createdAt));
      await connection.command({ type: "thread.mark-unread", commandId: newCommandId(), threadId: id(chatId) });
      await shell.until(() => (find(chatId)?.unread ? true : undefined));
    },

    async delete(chatId) {
      await requireChat(chatId);
      // T3 deletes the side chats of a chat with it.
      const sideChats = shell.summaries().filter((chat) => chat.sideChat && chat.parentId === chatId);
      await connection.command({ type: "thread.delete", commandId: newCommandId(), threadId: id(chatId) });
      await shell.until(() => (find(chatId) ? undefined : true));
      for (const { id: gone } of [{ id: chatId }, ...sideChats]) {
        loadedPages.delete(gone);
        await mcp.unregister(gone);
      }
    },

    async mergeBack(chatId) {
      await requireChat(chatId);
      const projection = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId) });
      const targetThreadId = resolveMergeBackTargetThreadId(projection);
      if (!targetThreadId) throw new LocalChatError("invalid", "Only a side chat or a fork goes back to its chat.");
      const run = resolveLatestMergeBackRun(projection);
      if (!run) throw new LocalChatError("refused", "The chat has no finished answer, or it works now.");
      await connection.command({
        type: "thread.merge_back",
        ...origin,
        commandId: newCommandId(),
        sourceThreadId: id(chatId),
        targetThreadId,
        sourcePoint: { type: "run", runId: run.id },
      });
    },

    async dropUnused(chatId) {
      const { lineage } = await requireChat(chatId);
      if (!lineage.sideChat) throw new LocalChatError("invalid", "Only a side chat goes away by itself.");
      if (summary(chatId).started) return;
      await connection.command({ type: "thread.delete", commandId: newCommandId(), threadId: id(chatId), onlyIfUnused: true });
      const kept = await shell.until(() => (find(chatId) ? (summary(chatId).started ? true : undefined) : false));
      if (!kept) await mcp.unregister(chatId);
    },

    async fork(input) {
      // The fork copies the permission mode of its source.
      await pending?.check(input.chatId);
      const source = await requireChat(input.chatId);
      await requireNew(input.newChatId);
      const workspace = input.workspace;
      if (workspace) await requireRepository(workspace, shell.folderPath(source.projectId));
      const { mcpServers = {}, ...otherSwitches } = source.toolOverrides ?? {};
      const sharedServers = Object.fromEntries(Object.entries(mcpServers).filter(([name]) => !name.startsWith("skynet-")));
      const hasOwnServer = Object.entries(mcpServers).some(([name, on]) => on && name.startsWith("skynet-"));
      if (hasOwnServer && !input.toolServer) {
        throw new LocalChatError("invalid", "The source chat has its own tool server, so the fork needs one too.");
      }
      const server = input.toolServer ? await mcp.register(input.newChatId, input.toolServer) : undefined;
      try {
        await connection.command({
          type: "thread.fork",
          ...origin,
          commandId: newCommandId(),
          sourceThreadId: source.id,
          targetThreadId: id(input.newChatId),
          sourcePoint: input.afterTurnId ? { type: "run", runId: id(input.afterTurnId) } : { type: "latest_stable" },
          ...(input.title ? { title: input.title } : {}),
          ...(input.sideChat ? { sideChat: true } : {}),
        });
      } catch (error) {
        if (server && error instanceof LocalChatError && error.code === "refused") await mcp.unregister(input.newChatId);
        throw error;
      }
      try {
        // T3 copied the source's switches. This replaces all of them before any message can start the CLI.
        await connection.command({
          type: "thread.tool-overrides.set",
          commandId: newCommandId(),
          threadId: id(input.newChatId),
          toolOverrides: { ...otherSwitches, mcpServers: { ...sharedServers, ...(server ? { [server]: true } : {}) } },
        });
        await shell.until(() => find(input.newChatId));
        if (workspace?.type === "new-worktree") {
          await moveToNewWorktree(context, input.newChatId, workspace);
        } else if (workspace) {
          const path = workspace.type === "existing-worktree" ? workspace.path : null;
          const branch = workspace.type === "existing-worktree" && workspace.branch ? workspace.branch : null;
          await connection.command({
            type: "thread.metadata.update",
            commandId: newCommandId(),
            threadId: id(input.newChatId),
            worktreePath: path,
            branch: branch === null ? null : id(branch),
          });
          await shell.until(() => (find(input.newChatId)?.worktreePath === path ? true : undefined));
        }
      } catch (error) {
        // A half-made fork could still reach the tools of the source chat.
        await discard(input.newChatId);
        throw error;
      }
      return summary(input.newChatId);
    },

    async search(query) {
      await shell.ready();
      // T3 searches messages only and wants 2 to 200 characters. Titles come from the list.
      const text = query.trim().slice(0, 200);
      if (!text) return [];
      const results = new Map<string, string>();
      for (const chat of shell.summaries()) if (chat.title.toLowerCase().includes(text.toLowerCase())) results.set(chat.id, chat.title);
      if (text.length >= 2) {
        const { matches } = await connection.call(ORCHESTRATION.searchThreads, { query: text, limit: 50 });
        const open = matches.filter((match) => !results.has(match.threadId));
        // Only a user's message holds text of Skynet. T3 gives one match per chat, and it can be in that text.
        for (let at = 0; at < open.length; at += SEARCH_READS) {
          const snippets = await Promise.all(open.slice(at, at + SEARCH_READS).map((match) => (match.source === "user" ? ownMatch(match, text) : match.snippet)));
          snippets.forEach((snippet, index) => {
            if (snippet !== null) results.set(open[at + index]!.threadId, snippet);
          });
        }
      }
      return [...results].map(([chatId, snippet]) => ({ chatId, snippet }));
    },

    async linkTitles(chatIds) {
      if (chatIds.length === 0) return [];
      await shell.ready();
      const found = await connection.call(ORCHESTRATION.getThreadLinkMetadata, { threadIds: chatIds.map((chatId) => id<never>(chatId)) });
      return Object.entries(found).map(([chatId, { title, projectId }]) => ({
        chatId,
        title,
        folder: projectId === null || shell.noProject(projectId) ? "" : shell.folderPath(projectId),
      }));
    },

    family: (chatId) => readFamily(context, chatId),
    ...createNativeWork(context),
    ...createProjectMove(context),
  };
}
