/** Old sessions of the CLIs. T3 reads Claude, Codex and Pi files itself, and asks ACP agents for their list. */
import type { Context } from "./context.ts";
import type { PendingImports } from "./pending-imports.ts";
import { projectFor } from "./project.ts";
import { ORCHESTRATION, WS_METHODS, id, type RpcInput } from "./t3.ts";
import { LocalChatError, type ImportApi } from "./types.ts";

/** T3 reads a whole chat to say which sessions it used, so only a few are read at a time. */
const READS_AT_ONCE = 6;

type Entry = Awaited<ReturnType<ImportApi["scan"]>>[number];
type Result = Awaited<ReturnType<ImportApi["import"]>>[number];
type AcpSession = RpcInput<typeof WS_METHODS.serverImportAcpRegistrySession>;

/** Without `pending`, a folder import is refused: a stop in the middle could leave its chats on full access. */
export function createImport(context: Context, pending?: PendingImports): ImportApi {
  const { connection, shell } = context;
  /** How to import each entry of the last scan. */
  let found = new Map<string, () => Promise<ReadonlyArray<string>>>();
  /** How to delete the entries whose agent can do that. */
  let deletable = new Map<string, () => Promise<unknown>>();
  /** Two scans can run at the same time, and the older one can end last. */
  let scans = 0;
  let shownScan = 0;
  /** The last scan of each account and folder. A full scan that was already running adds it again. */
  const accountScans = new Map<string, { readonly ended: number; readonly next: typeof found; readonly nextDeletable: typeof deletable }>();
  /** The CLI sessions of each chat, for as long as the chat does not change. */
  const used = new Map<string, { readonly updatedAt: string; readonly sessions: ReadonlyArray<string> }>();

  /** T3 has no call for the projects alone. The first item of the list stream has them all. */
  async function projects() {
    let stop = () => {};
    try {
      return await new Promise<ReadonlyArray<{ readonly id: AcpSession["projectId"]; readonly workspaceRoot: string }>>((resolve, reject) => {
        stop = connection.subscribe(
          ORCHESTRATION.subscribeShell,
          () => ({}),
          (item) => {
            if (item.kind === "snapshot") resolve(item.snapshot.projects);
          },
          reject,
        );
      });
    } finally {
      stop();
    }
  }

  async function importFolder(folder: string): Promise<ReadonlyArray<string>> {
    if (!pending) throw new LocalChatError("unsupported", "A folder import needs a state file (`stateFile`) for its permission modes.");
    const projectId = await projectFor(context, folder);
    const imported = () => shell.summaries().filter((chat) => chat.id.startsWith("import:") && shell.thread(chat.id).projectId === projectId);
    const before = new Set(imported().map((chat) => chat.id));
    const end = pending.begin(projectId);
    let complete = false;
    try {
      const { importedCount } = await connection.call(WS_METHODS.agentSessionsImport, { projectId: id(projectId), expectedWorkspaceRoot: folder });
      const ids = await shell.until(() => {
        const added = imported().filter((chat) => !before.has(chat.id));
        return added.length >= importedCount ? added.map((chat) => chat.id) : undefined;
      });
      // T3 gives these chats full access, and its import takes no mode. Nobody chose that, so they ask first.
      await Promise.all(ids.map((chatId) => pending.secure(chatId)));
      complete = true;
      return ids;
    } finally {
      end(complete);
    }
  }

  async function importAcp(session: AcpSession): Promise<ReadonlyArray<string>> {
    const { threadId } = await connection.call(WS_METHODS.serverImportAcpRegistrySession, session);
    await shell.until(() => shell.summaries().find((chat) => chat.id === threadId));
    return [threadId];
  }

  return {
    async scan(only) {
      await shell.ready();
      const turn = ++scans;
      const next: typeof found = new Map();
      const nextDeletable: typeof deletable = new Map();
      const entries: Entry[] = [];
      const { candidates } = only ? { candidates: [] } : await connection.call(WS_METHODS.agentSessionsScan, {});
      for (const { path, title, sources, threadCount, lastActiveAt, git, projectId } of candidates) {
        const entryId = `folder:${path}`;
        next.set(entryId, () => importFolder(path));
        entries.push({ id: entryId, driver: sources.join(", "), title, folder: path, updatedAt: lastActiveAt ?? "", chats: threadCount, git: git !== null, known: (projectId ?? shell.projectIdForFolder(path)) !== undefined });
      }

      const { providers } = await connection.call(WS_METHODS.serverGetConfig, {});
      const accounts = providers.filter((provider) => provider.enabled && provider.nativeSessions?.canList && (!only || provider.instanceId === only.account));
      if (only && accounts.length === 0) throw new LocalChatError("unsupported", `T3 has no session list for the account ${only.account}.`);
      const target = only && (await projectFor(context, only.folder));
      const all = accounts.length ? await projects() : [];
      for (const project of target ? all.filter((entry) => entry.id === target) : all) {
        for (const { instanceId, driver, nativeSessions } of accounts) {
          let cursor: string | undefined;
          try {
            do {
              const page = await connection.call(WS_METHODS.serverListAcpRegistrySessions, {
                instanceId,
                projectId: project.id,
                ...(cursor ? { cursor: id(cursor) } : {}),
              });
              for (const session of page.sessions) {
                // T3 runs an imported session in the project's folder, so a session of another folder does not belong to it.
                if (session.cwd !== project.workspaceRoot || (session.importedThreadId && !session.nativeHistoryPending)) continue;
                const entryId = `${instanceId}:${session.sessionId}`;
                if (!only && next.has(entryId)) continue;
                const title = session.title?.trim() || null;
                const updatedAt = session.updatedAt?.trim() || null;
                next.set(entryId, () => importAcp({ instanceId, projectId: project.id, sessionId: session.sessionId, title: title && id(title), updatedAt: updatedAt && id(updatedAt) }));
                // T3 keeps a session that one of its chats uses.
                const canDelete = nativeSessions?.canDelete === true && !session.importedThreadId;
                if (canDelete) nextDeletable.set(entryId, () => connection.call(WS_METHODS.serverDeleteAcpRegistrySession, { instanceId, projectId: project.id, sessionId: session.sessionId }));
                else nextDeletable.delete(entryId);
                entries.push({ id: entryId, driver, title: title ?? session.sessionId, folder: session.cwd, updatedAt: updatedAt ?? "", ...(canDelete ? { canDelete } : {}) });
              }
              cursor = page.longNextCursor ?? page.nextCursor ?? undefined;
            } while (cursor);
          } catch (error) {
            entries.push({ id: `error:${instanceId}:${project.id}`, driver, title: instanceId, folder: project.workspaceRoot, updatedAt: "", error: (error as Error).message });
          }
        }
      }
      // A scan of one account keeps the entries of the others, so each of them can still be imported.
      const add = (scan: { readonly next: typeof found; readonly nextDeletable: typeof deletable }) => {
        for (const [entryId, run] of scan.next) {
          found.set(entryId, run);
          const remove = scan.nextDeletable.get(entryId);
          if (remove) deletable.set(entryId, remove);
          else deletable.delete(entryId);
        }
      };
      if (only) {
        accountScans.set(JSON.stringify([only.account, target]), { ended: ++scans, next, nextDeletable });
        add({ next, nextDeletable });
      } else if (turn > shownScan) {
        shownScan = turn;
        found = next;
        deletable = nextDeletable;
        for (const scan of accountScans.values()) if (scan.ended > turn) add(scan);
      }
      return entries;
    },

    async delete(sessionId) {
      const run = deletable.get(sessionId);
      if (!run) throw new LocalChatError("not_found", "The last scan has no such session that its agent can delete.");
      await run();
      found.delete(sessionId);
      deletable.delete(sessionId);
    },

    async used(folder) {
      await shell.ready();
      const projectId = shell.projectIdForFolder(folder);
      const chats = shell.summaries().filter((chat) => shell.thread(chat.id).projectId === projectId);
      const sessions = new Set<string>();
      for (let start = 0; start < chats.length; start += READS_AT_ONCE) {
        await Promise.all(chats.slice(start, start + READS_AT_ONCE).map(async ({ id: chatId, updatedAt }) => {
          let known = used.get(chatId);
          if (known?.updatedAt !== updatedAt) {
            const { providerThreads } = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId) });
            known = { updatedAt, sessions: providerThreads.flatMap((entry) => entry.nativeThreadRef?.nativeId ?? []) };
            used.set(chatId, known);
          }
          for (const session of known.sessions) sessions.add(session);
        }));
      }
      return [...sessions];
    },

    async import(sessionIds) {
      const results: Result[] = [];
      for (const sessionId of sessionIds) {
        const run = found.get(sessionId);
        if (!run) {
          results.push({ sessionId, chatId: null, error: "This session is not in the last scan. Scan again." });
          continue;
        }
        try {
          const chatIds = await run();
          if (chatIds.length === 0) results.push({ sessionId, chatId: null, error: "T3 found nothing new to import in this folder." });
          for (const chatId of chatIds) results.push({ sessionId, chatId, error: null });
        } catch (error) {
          results.push({ sessionId, chatId: null, error: (error as Error).message });
        }
      }
      return results;
    },
  };
}
