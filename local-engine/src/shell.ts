/** The live list of all chats and folders. One subscription serves every feature file. */
import type { T3Connection } from "./connection.ts";
import { toSummary, unknownKind } from "./ids.ts";
import { DateTime, ORCHESTRATION, WS_METHODS, type T3ShellItem, type T3ThreadShell } from "./t3.ts";
import { LocalChatError, type ChatSummary, type Unsubscribe } from "./types.ts";

type Folder = Extract<T3ShellItem, { kind: "project.updated" }>["project"];

export class Shell {
  readonly #threads = new Map<string, T3ThreadShell>();
  readonly #folders = new Map<string, Folder>();
  /** The terminals that run a program, for each chat. */
  readonly #running = new Map<string, Set<string>>();
  readonly #listeners = new Set<() => void>();
  readonly #errors = new Set<(error: LocalChatError) => void>();
  readonly #ready: Promise<void>;
  /** T3 keeps the chats without a project in one project of its own, in this folder. */
  #scratch: string | undefined;
  #error: LocalChatError | undefined;
  /** False while the archived chats are missing from the list. */
  #whole = false;
  #retry: ReturnType<typeof setTimeout> | undefined;
  #stop: Unsubscribe;
  #stopConfig: Unsubscribe;
  #stopTerminals: Unsubscribe;

  constructor(connection: T3Connection) {
    let resolve: () => void = () => {};
    let reject: (error: LocalChatError) => void = () => {};
    this.#ready = new Promise((ok, no) => ([resolve, reject] = [ok, no]));
    this.#ready.catch(() => {});
    const notify = () => {
      for (const listener of [...this.#listeners]) listener();
    };
    const fail = (error: LocalChatError) => {
      this.#error = error;
      reject(error);
      for (const listener of [...this.#errors]) listener(error);
    };
    // The live snapshot never holds archived chats: `archivedThreads` is always empty in it. They
    // come from a second call. Changes that arrive before its answer wait, so they apply after it.
    let waiting: T3ShellItem[] | undefined;
    const askArchive = (snapshot?: T3ShellItem, wait = 1000) => {
      const held: T3ShellItem[] = (waiting = []);
      const show = (archived: ReadonlyArray<T3ThreadShell>, whole: boolean) => {
        waiting = undefined;
        this.#whole = whole;
        if (snapshot) this.#apply(snapshot);
        for (const thread of archived) this.#threads.set(thread.id, thread);
        for (const change of held) this.#apply(change);
        resolve();
        notify();
      };
      connection.call(ORCHESTRATION.getArchivedShellSnapshot, {}).then(
        (archive) => {
          if (waiting === held) show(archive.threads, true);
        },
        (error: LocalChatError) => {
          // A lost connection brings a new snapshot, which asks again.
          if (waiting !== held || error.code === "disconnected") return;
          // The other chats must not wait for the archived ones.
          show([], false);
          if (!this.#error) this.#retry = setTimeout(() => askArchive(undefined, Math.min(wait * 2, 30_000)), wait);
        },
      );
    };
    // No cursor: after a reconnect the server sends the whole list again.
    this.#stop = connection.subscribe(
      ORCHESTRATION.subscribeShell,
      () => ({}),
      (item) => {
        if (item.kind !== "snapshot" || item.resolvedRepositoryIdentityRoots) {
          if (waiting) return void waiting.push(item);
          this.#apply(item);
          return notify();
        }
        clearTimeout(this.#retry);
        askArchive(item);
      },
      fail,
    );
    this.#stopConfig = connection.subscribe(
      WS_METHODS.subscribeServerConfig,
      () => ({}),
      (event) => {
        if (event.type !== "snapshot" || event.config.scratchWorkspaceRoot === this.#scratch) return;
        this.#scratch = event.config.scratchWorkspaceRoot;
        notify();
      },
      // The list itself reports a lost connection.
      () => {},
    );
    this.#stopTerminals = connection.subscribe(
      WS_METHODS.subscribeTerminalMetadata,
      () => ({}),
      (event) => {
        // T3 sends each change of a terminal. Only the number on a chat's row is of interest here.
        const counts = () => [...this.#running].map(([chatId, { size }]) => `${chatId} ${size}`).sort().join("\n");
        const before = counts();
        if (event.type === "snapshot") {
          this.#running.clear();
          for (const terminal of event.terminals) this.#setRunning(terminal.threadId, terminal.terminalId, terminal.hasRunningSubprocess);
        } else if (event.type === "upsert") {
          this.#setRunning(event.terminal.threadId, event.terminal.terminalId, event.terminal.hasRunningSubprocess);
        } else {
          this.#setRunning(event.threadId, event.terminalId, false);
        }
        if (counts() !== before) notify();
      },
      () => {},
    );
  }

  ready(): Promise<void> {
    return this.#ready;
  }

  thread(chatId: string): T3ThreadShell {
    const thread = this.#threads.get(chatId);
    if (!thread) throw new LocalChatError("not_found", `There is no chat ${chatId}.`);
    return thread;
  }

  /** True when T3 does not have the chat. A list without its archived chats does not say so. */
  isGone(chatId: string): boolean {
    return this.#whole && !this.#threads.has(chatId);
  }

  threads(): Iterable<T3ThreadShell> {
    return this.#threads.values();
  }

  folderPath(projectId: string): string {
    return this.#folders.get(projectId)?.workspaceRoot ?? "";
  }

  /** The project is T3's own one for the chats that have no project. */
  noProject(projectId: string): boolean {
    return this.#scratch !== undefined && this.folderPath(projectId) === this.#scratch;
  }

  folders(): ReadonlyArray<{ readonly id: string; readonly path: string }> {
    return [...this.#folders.values()].map((project) => ({ id: project.id, path: project.workspaceRoot }));
  }

  /** The main remote of each project. */
  repositoryIdentities() {
    return [...this.#folders.values()].map((project) => project.repositoryIdentity);
  }

  /** The main remote of one project. */
  repositoryIdentity(projectId: string) {
    return this.#folders.get(projectId)?.repositoryIdentity;
  }

  projectIdForFolder(folder: string): string | undefined {
    // T3 saves the folder of a project without a slash at the end.
    const path = folder.replace(/(?<=.)\/+$/, "");
    for (const project of this.#folders.values()) if (project.workspaceRoot === path) return project.id;
    return undefined;
  }

  /** The project whose main remote is this repository. */
  projectIdForRepository(host: string, repository: string): string | undefined {
    // An SSH remote does not say the port of the web address.
    for (const name of [host, host.replace(/:\d+$/, "")]) {
      const key = `${name}/${repository}`.toLowerCase();
      for (const project of this.#folders.values()) if (project.repositoryIdentity?.canonicalKey.toLowerCase() === key) return project.id;
    }
    return undefined;
  }

  summary(thread: T3ThreadShell): ChatSummary {
    return toSummary(thread, this.folderPath(thread.projectId), this.noProject(thread.projectId), this.#running.get(thread.id)?.size);
  }

  summaries(): ReadonlyArray<ChatSummary> {
    return [...this.#threads.values()].map((thread) => this.summary(thread));
  }

  onChange(listener: () => void, onError: (error: LocalChatError) => void): Unsubscribe {
    this.#listeners.add(listener);
    this.#errors.add(onError);
    if (this.#error) onError(this.#error);
    return () => {
      this.#listeners.delete(listener);
      this.#errors.delete(onError);
    };
  }

  /** Waits until the list satisfies `test`, or `signal` ends the wait. A committed command shows here a moment later. */
  async until<T>(test: () => T | undefined, timeoutMs = 10_000, signal?: AbortSignal): Promise<T> {
    await this.#ready;
    signal?.throwIfAborted();
    const now = test();
    if (now !== undefined) return now;
    return new Promise((resolve, reject) => {
      const finish = (action: () => void) => {
        clearTimeout(timer);
        stop();
        action();
      };
      const timer = setTimeout(
        () => finish(() => reject(new LocalChatError("disconnected", "The T3 server did not confirm the change in time."))),
        timeoutMs,
      );
      const stop = this.onChange(
        () => {
          const value = test();
          if (value !== undefined) finish(() => resolve(value));
        },
        (error) => queueMicrotask(() => finish(() => reject(error))),
      );
      signal?.addEventListener("abort", () => finish(() => reject(signal.reason)), { once: true });
    });
  }

  close(): void {
    clearTimeout(this.#retry);
    this.#stop();
    this.#stopConfig();
    this.#stopTerminals();
  }

  #setRunning(chatId: string, terminalId: string, running: boolean): void {
    const terminals = this.#running.get(chatId) ?? new Set();
    if (running) terminals.add(terminalId);
    else terminals.delete(terminalId);
    if (terminals.size) this.#running.set(chatId, terminals);
    else this.#running.delete(chatId);
  }

  #apply(item: T3ShellItem): void {
    switch (item.kind) {
      case "snapshot":
        if (item.resolvedRepositoryIdentityRoots) {
          // Not a list: it only carries the git identity that T3 found for these folders.
          for (const { id, repositoryIdentity } of item.snapshot.projects) {
            const folder = this.#folders.get(id);
            if (folder) this.#folders.set(id, { ...folder, repositoryIdentity });
          }
          return;
        }
        this.#threads.clear();
        this.#folders.clear();
        for (const thread of item.snapshot.threads) this.#threads.set(thread.id, thread);
        for (const project of item.snapshot.projects) this.#folders.set(project.id, project);
        return;
      case "project.updated":
        this.#folders.set(item.project.id, item.project);
        return;
      case "project.removed":
        this.#folders.delete(item.projectId);
        return;
      case "thread.updated":
        this.#threads.set(item.thread.id, item.thread);
        return;
      case "thread.patched": {
        const thread = this.#threads.get(item.threadId);
        if (thread) this.#threads.set(item.threadId, { ...thread, ...item.patch } as T3ThreadShell);
        return;
      }
      case "thread.removed": {
        // T3 also sends this for an archived chat, without `deleted` and without the time.
        const thread = this.#threads.get(item.threadId);
        if (item.deleted) this.#threads.delete(item.threadId);
        else if (thread) this.#threads.set(item.threadId, { ...thread, archivedAt: thread.archivedAt ?? DateTime.nowUnsafe() });
        return;
      }
      case "cursor":
      case "synchronized":
        return; // Resume positions. This subscription starts from the whole list each time.
      case "snapshot-required":
        return; // Only an answer to a resume position, which this subscription never sends.
      default:
        unknownKind("chat list change", item);
    }
  }
}
