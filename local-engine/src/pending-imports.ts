/**
 * T3 gives the chats of a folder import full access, and the adapter changes that afterwards. This file
 * remembers on disk which chats it still has to change, so a stop between the two steps leaves no chat open.
 */
import { closeSync, existsSync, fsyncSync, mkdirSync, openSync, readFileSync, renameSync, writeSync } from "node:fs";
import { dirname } from "node:path";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { id } from "./t3.ts";
import { LocalChatError, type TurnsApi } from "./types.ts";

const isImported = (chatId: string) => chatId.startsWith("import:");

export class PendingImports {
  readonly #context: Context;
  readonly #file: string;
  /** For each T3 project with an import: the imported chats that are safe. Each other one is not safe yet. */
  readonly #safe = new Map<string, Set<string>>();
  readonly #running = new Map<string, Promise<void>>();
  readonly #stop: () => void;

  constructor(context: Context, file: string) {
    this.#context = context;
    this.#file = file;
    if (existsSync(file)) {
      try {
        const stored = JSON.parse(readFileSync(file, "utf8")) as Record<string, ReadonlyArray<string>>;
        for (const [projectId, chatIds] of Object.entries(stored)) this.#safe.set(projectId, new Set(chatIds));
      } catch (cause) {
        throw new LocalChatError("invalid", `The list of unfinished imports cannot be read: ${file}`, { cause });
      }
    }
    // T3 can write a chat after the connection ended, so the check runs for each change of the list.
    this.#stop = context.shell.onChange(() => this.#secureAll(), () => {});
    void context.shell.ready().then(() => this.#secureAll(), () => {});
  }

  /** Call it before T3 starts the import. From here on, each new imported chat of the project is unsafe. */
  begin(projectId: string): void {
    // T3 imports a deleted chat again under its old id, so only chats that exist now stay safe.
    this.#save(projectId, new Set(this.#imported(projectId).filter((chatId) => !this.#isUnsafe(chatId))));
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
    throw new LocalChatError("refused", "The import of this chat is not complete: its permission mode is not confirmed yet. Try again in a moment.");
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
      setPermissionMode: async (chatId, mode, onlyThisChat, expected) => {
        await this.check(chatId);
        return turns.setPermissionMode(chatId, mode, onlyThisChat, expected);
      },
    };
  }

  close(): void {
    this.#stop();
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
    this.#save(projectId, new Set(this.#safe.get(projectId)).add(chatId));
  }

  /** The file first: a chat is safe in memory only when it is safe after a restart too. */
  #save(projectId: string, safe: Set<string>): void {
    const all = Object.fromEntries([...this.#safe, [projectId, safe] as const].map(([key, chatIds]) => [key, [...chatIds]]));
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
    this.#safe.set(projectId, safe);
  }
}
