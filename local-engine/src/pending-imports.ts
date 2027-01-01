/**
 * T3 gives the chats of a folder import full access, and the adapter changes that afterwards. This file
 * remembers on disk which chats it still has to change, so a stop between the two steps leaves no chat open.
 */
import { closeSync, existsSync, fsyncSync, mkdirSync, openSync, readFileSync, renameSync, rmSync, writeSync } from "node:fs";
import { dirname } from "node:path";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { id } from "./t3.ts";
import { LocalChatError, type HandoffApi, type TurnsApi } from "./types.ts";

/** T3 can go on with an import for some time after the connection that asked for it broke. */
const LATE_MS = 10 * 60_000;

const isImported = (chatId: string) => chatId.startsWith("import:");

export class PendingImports {
  readonly #context: Context;
  readonly #file: string;
  /** For each T3 project with an import: the imported chats that are safe. Each other one is not safe yet. */
  readonly #safe = new Map<string, Set<string>>();
  readonly #running = new Map<string, Promise<void>>();
  readonly #stops: ReadonlyArray<() => void>;
  /** The imports that run now, and the last one of each project. */
  readonly #active = new Set<{ readonly projectId: string }>();
  readonly #latest = new Map<string, object>();
  readonly #lateMs: number;
  /** The last time that an import or the connection broke. */
  #brokeAt = Date.now();
  #closed = false;

  constructor(context: Context, file: string, lateMs = LATE_MS) {
    this.#context = context;
    this.#file = file;
    this.#lateMs = lateMs;
    if (existsSync(file)) {
      try {
        const stored = JSON.parse(readFileSync(file, "utf8")) as Record<string, ReadonlyArray<string>>;
        for (const [projectId, chatIds] of Object.entries(stored)) this.#safe.set(projectId, new Set(chatIds));
      } catch (cause) {
        throw new LocalChatError("invalid", `The list of unfinished imports cannot be read: ${file}`, { cause });
      }
    }
    // T3 can write a chat after the connection ended, so the check runs for each change of the list.
    this.#stops = [
      context.shell.onChange(() => this.retry(), () => {}),
      context.connection.onState((state) => {
        if (state !== "connected") this.#brokeAt = Date.now();
      }),
    ];
    void context.shell.ready().then(() => this.retry(), () => {});
  }

  /**
   * Call it before T3 starts the import. From here on, each new imported chat of the project is unsafe.
   * Call the result at the end: with `true` when T3 answered and each new chat is safe.
   */
  begin(projectId: string): (complete: boolean) => void {
    // An older import that broke can still write chats, so the end of this one does not prove that all are there.
    const isOnly = !this.#safe.has(projectId);
    // T3 imports a deleted chat again under its old id, so only chats that exist now stay safe.
    this.#save(projectId, new Set(this.#imported(projectId).filter((chatId) => !this.#isUnsafe(chatId))));
    const run = { projectId };
    this.#active.add(run);
    this.#latest.set(projectId, run);
    return (complete) => {
      this.#active.delete(run);
      if (!complete) this.#brokeAt = Date.now();
      else if (isOnly && !this.#closed && this.#latest.get(projectId) === run) this.#forget(projectId);
    };
  }

  /** Changes each unsafe chat that T3 shows, and drops the projects that can get no more of them. */
  retry(): void {
    if (this.#closed) return;
    this.#secureAll();
    if (this.#context.connection.state !== "connected" || Date.now() - this.#brokeAt < this.#lateMs) return;
    for (const projectId of [...this.#safe.keys()]) {
      if ([...this.#active].some((run) => run.projectId === projectId)) continue;
      try {
        this.#forget(projectId);
      } catch {
        // The record stays, and the next change tries again.
      }
    }
  }

  /** No import runs, and each imported chat that T3 shows is safe. */
  get confirmed(): boolean {
    return this.#active.size === 0 && [...this.#safe.keys()].every((projectId) => this.#allSafe(projectId));
  }

  /** Changes the chat to `approval-required` and waits until T3 shows it. Does nothing for a safe chat. */
  secure(chatId: string): Promise<void> {
    if (!this.#isUnsafe(chatId)) return Promise.resolve();
    let run = this.#running.get(chatId);
    if (!run) {
      run = this.#secure(chatId).finally(() => this.#running.delete(chatId));
      this.#running.set(chatId, run);
    }
    return run;
  }

  /** Refuses the use of a chat that can still have the full access of its import. */
  async check(chatId: string): Promise<void> {
    if (!isImported(chatId)) return;
    await this.#context.shell.ready();
    if (!this.#isUnsafe(chatId)) return;
    this.secure(chatId).catch(() => {});
    throw new LocalChatError("refused", "The import of this chat is not complete: its permission mode is not confirmed yet. Try again in a moment.", { reason: "import_unfinished" });
  }

  /** The same turns API, but no turn starts in an unsafe chat and nobody changes its mode. */
  guard(turns: TurnsApi): TurnsApi {
    return {
      ...turns,
      send: async (chatId, input) => {
        await this.check(chatId);
        return turns.send(chatId, input);
      },
      resumeQueue: async (chatId, turnId) => {
        await this.check(chatId);
        return turns.resumeQueue(chatId, turnId);
      },
      resume: async (chatId) => {
        await this.check(chatId);
        return turns.resume(chatId);
      },
      retrySetup: async (chatId, turnId) => {
        await this.check(chatId);
        return turns.retrySetup(chatId, turnId);
      },
      editQueued: async (chatId, turnId, text) => {
        await this.check(chatId);
        return turns.editQueued(chatId, turnId, text);
      },
      promoteQueued: async (chatId, turnId) => {
        await this.check(chatId);
        return turns.promoteQueued(chatId, turnId);
      },
      setPermissionMode: async (chatId, ...rest) => {
        await this.check(chatId);
        return turns.setPermissionMode(chatId, ...rest);
      },
    };
  }

  /** The same handoff API, but no unsafe chat moves: the other computer would take its full access. */
  guardMoves(handoff: HandoffApi): HandoffApi {
    return {
      ...handoff,
      start: async (chatId, ...rest) => {
        await this.check(chatId);
        return handoff.start(chatId, ...rest);
      },
      retry: async (chatId) => {
        await this.check(chatId);
        return handoff.retry(chatId);
      },
      // A move of a deleted chat can still wait when T3 imports that chat again under its old id.
      proceed: async (chatId, step) => {
        if (step === "start" || step === "go") await this.check(chatId);
        return handoff.proceed(chatId, step);
      },
    };
  }

  close(): void {
    this.#closed = true;
    for (const stop of this.#stops) stop();
  }

  #allSafe(projectId: string): boolean {
    return this.#imported(projectId).every((chatId) => !this.#isUnsafe(chatId));
  }

  #forget(projectId: string): void {
    if (this.#allSafe(projectId)) this.#save(projectId, null);
  }

  #imported(projectId: string): string[] {
    const { shell } = this.#context;
    return shell.summaries().map((chat) => chat.id).filter((chatId) => isImported(chatId) && shell.thread(chatId).projectId === projectId);
  }

  #isUnsafe(chatId: string): boolean {
    if (!isImported(chatId)) return false;
    const { shell } = this.#context;
    // A chat that the list does not show yet has no known project.
    if (!shell.summaries().some((chat) => chat.id === chatId)) return this.#safe.size > 0;
    const safe = this.#safe.get(shell.thread(chatId).projectId);
    return safe !== undefined && !safe.has(chatId);
  }

  #secureAll(): void {
    for (const projectId of this.#safe.keys()) {
      // After a failure, the next change of the list or the next use of the chat tries again.
      for (const chatId of this.#imported(projectId)) this.secure(chatId).catch(() => {});
    }
  }

  async #secure(chatId: string): Promise<void> {
    const { connection, shell } = this.#context;
    const confirmed = () => shell.thread(chatId).runtimeMode === "approval-required";
    if (!confirmed()) {
      await connection.command({ type: "thread.runtime-mode.set", commandId: newCommandId(), threadId: id(chatId), runtimeMode: "approval-required" });
      await shell.until(() => (confirmed() ? true : undefined));
    }
    const { projectId } = shell.thread(chatId);
    const safe = this.#safe.get(projectId);
    if (safe) this.#save(projectId, new Set(safe).add(chatId));
  }

  /** The file first: a chat is safe in memory only when it is safe after a restart too. */
  #save(projectId: string, safe: Set<string> | null): void {
    // A new session with the same computer owns the file now.
    if (this.#closed) throw new LocalChatError("disconnected", "The session of this import ended.");
    const next = new Map(this.#safe);
    if (safe) next.set(projectId, safe);
    else next.delete(projectId);
    if (next.size === 0) {
      rmSync(this.#file, { force: true });
      this.#safe.clear();
      return;
    }
    const all = Object.fromEntries([...next].map(([key, chatIds]) => [key, [...chatIds]]));
    mkdirSync(dirname(this.#file), { recursive: true, mode: 0o700 });
    const temporary = `${this.#file}.${process.pid}`;
    const handle = openSync(temporary, "w", 0o600);
    try {
      writeSync(handle, JSON.stringify(all));
      fsyncSync(handle);
    } finally {
      closeSync(handle);
    }
    renameSync(temporary, this.#file);
    if (safe) this.#safe.set(projectId, safe);
    else this.#safe.delete(projectId);
  }
}
