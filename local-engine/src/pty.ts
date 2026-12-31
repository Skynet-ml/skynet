/** One T3 terminal: `terminal.ts` shows it to the user, `providers.ts` runs a CLI's own login in it. */
import type { T3Connection } from "./connection.ts";
import { unknownKind } from "./ids.ts";
import { chunkTerminalWrite, id, WS_METHODS, type RpcStreamValue } from "./t3.ts";
import type { TerminalSession } from "./types.ts";

export type PtyOutput =
  | { readonly type: "data"; readonly data: string }
  | { readonly type: "activity"; readonly running: boolean; readonly command?: string }
  | { readonly type: "exit"; readonly code: number | null };

export interface PtyInput {
  readonly threadId: string;
  readonly terminalId: string;
  readonly cwd: string;
  readonly worktreePath?: string | null;
  readonly columns: number;
  readonly rows: number;
  /** T3 gives the shell this account's own environment. */
  readonly account?: string;
  readonly env?: Readonly<Record<string, string>>;
  /** T3 closes the terminal when the chat is settled. */
  readonly stopOnSettle?: boolean;
}

const RESET_SCREEN = "\x1bc";
// A program that prints nothing gets its input after this time.
const SILENT_START_MS = 2_000;

export async function openPty(connection: T3Connection, input: PtyInput, onOutput: (output: PtyOutput) => void): Promise<TerminalSession> {
  const key = { threadId: input.threadId, terminalId: input.terminalId };
  await connection.call(WS_METHODS.terminalOpen, {
    ...key,
    cwd: input.cwd,
    worktreePath: input.worktreePath ?? null,
    cols: input.columns,
    rows: input.rows,
    ...(input.account === undefined ? {} : { providerInstanceId: id(input.account) }),
    ...(input.env === undefined ? {} : { env: input.env }),
    ...(input.stopOnSettle === undefined ? {} : { stopOnSettle: input.stopOnSettle }),
  });

  let cursor: { afterSequence: number; sessionGeneration: string } | undefined;
  let ended = false;
  let stop = () => {};
  // On the first input T3 runs `stty` on the terminal in a session of its own. If the shell does not own
  // the terminal yet, `stty` takes it, and macOS revokes it when `stty` ends: the shell reads end of file
  // and exits with 0. The first output shows that the shell owns it, so input waits for that.
  const started = Promise.withResolvers<void>();
  const silent = setTimeout(started.resolve, SILENT_START_MS);
  const show = (data: string) => {
    started.resolve();
    onOutput({ type: "data", data });
  };
  const end = (code: number | null) => {
    if (ended) return;
    ended = true;
    started.resolve();
    clearTimeout(silent);
    stop();
    onOutput({ type: "exit", code });
  };
  const onEvent = (event: RpcStreamValue<typeof WS_METHODS.terminalAttach>) => {
    if (ended) return;
    if ("sequence" in event && event.sequence !== undefined && cursor) cursor = { ...cursor, afterSequence: event.sequence };
    switch (event.type) {
      case "snapshot":
      case "restarted": {
        const { snapshot } = event;
        const again = cursor !== undefined && snapshot.incremental !== true;
        cursor =
          snapshot.sequence === undefined || snapshot.sessionGeneration === undefined
            ? undefined
            : { afterSequence: snapshot.sequence, sessionGeneration: snapshot.sessionGeneration };
        // The whole history came again, so the reader must not add it to what it has.
        const data = (again ? RESET_SCREEN : "") + snapshot.history;
        if (data !== "") show(data);
        if (snapshot.status === "exited" || snapshot.status === "error") end(snapshot.exitCode);
        return;
      }
      case "output":
        show(event.data);
        return;
      case "cleared":
        onOutput({ type: "data", data: RESET_SCREEN });
        return;
      case "error":
        onOutput({ type: "data", data: `\r\n${event.message}\r\n` });
        return;
      case "exited":
        end(event.exitCode);
        return;
      case "closed":
        end(null);
        return;
      case "activity":
        // It tells only changes. The list below also tells what runs when this view opens.
        return;
      default:
        unknownKind("terminal event", event);
    }
  };
  // No `cwd`: with it T3 would start a new shell by itself when this one is gone.
  const leaveOutput = connection.subscribe(WS_METHODS.terminalAttach, () => ({ ...key, ...cursor }), onEvent, () => end(null));
  let running = false;
  let command: string | undefined;
  const leaveList = connection.subscribe(WS_METHODS.subscribeTerminalMetadata, () => ({}), (event) => {
    if (ended || event.type === "remove") return;
    const own = (event.type === "snapshot" ? event.terminals : [event.terminal]).find(
      (terminal) => terminal.threadId === key.threadId && terminal.terminalId === key.terminalId,
    );
    if (own === undefined) return;
    // Without a program the label is only the name of the terminal.
    const next = own.hasRunningSubprocess ? own.label : undefined;
    if (own.hasRunningSubprocess === running && next === command) return;
    running = own.hasRunningSubprocess;
    command = next;
    onOutput({ type: "activity", running, ...(command ? { command } : {}) });
  }, () => {}); // Without the list the terminal still works.
  const unsubscribe = () => {
    leaveOutput();
    leaveList();
  };
  stop = unsubscribe;
  if (ended) unsubscribe();

  return {
    async write(data) {
      await started.promise;
      for (const chunk of chunkTerminalWrite(data)) {
        if (chunk !== "") await connection.call(WS_METHODS.terminalWrite, { ...key, data: chunk });
      }
    },
    async resize(columns, rows) {
      await connection.call(WS_METHODS.terminalResize, { ...key, cols: columns, rows });
    },
    async clear() {
      await connection.call(WS_METHODS.terminalClear, { ...key });
    },
    detach() {
      ended = true;
      started.resolve();
      clearTimeout(silent);
      unsubscribe();
    },
    async close() {
      await connection.call(WS_METHODS.terminalClose, { ...key, deleteHistory: true });
    },
  };
}
