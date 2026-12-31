import { contextBridge, ipcRenderer, type IpcRendererEvent } from "electron";

/**
 * The bridge of the user's own interface, `window.skynetInterface`. It has the
 * chats and the engine, and nothing else of the desktop app. The main process
 * passes each request on only when it comes from the page that the user trusts.
 */

interface Answer {
  id: number;
  type: string;
  value: unknown;
}

let last = 0;
const waiting = new Map<number, (answer: Answer) => void>();
ipcRenderer.on("interface-page:answer", (_event: IpcRendererEvent, answer: Answer) => waiting.get(answer.id)?.(answer));

function open(op: string, args: unknown[], onAnswer: (answer: Answer) => void): number {
  const id = ++last;
  waiting.set(id, onAnswer);
  try {
    ipcRenderer.send("interface-page:ask", { id, op, args });
  } catch (error) {
    // A value that cannot be copied, such as a function.
    waiting.delete(id);
    throw error;
  }
  return id;
}

/** A refused request rejects with `{ code, message, reason }`. */
function ask(op: string, args: unknown[]): Promise<unknown> {
  return new Promise((resolve, reject) => {
    const id = open(op, args, ({ type, value }) => {
      waiting.delete(id);
      if (type === "error") reject(value);
      else resolve(value);
    });
  });
}

function stop(id: number): void {
  if (waiting.delete(id)) ipcRenderer.send("interface-page:ask", { id: 0, op: "stop", args: [id] });
}

contextBridge.exposeInMainWorld("skynetInterface", {
  version: 1,
  call: (group: string, method: string, ...args: unknown[]) => ask("call", [group, method, ...args]),
  watch: (
    group: string,
    method: string,
    args: unknown[],
    onValue: (value: unknown) => void,
    onError: (error: unknown) => void,
  ): (() => void) => {
    const id = open("watch", [group, method, args], ({ type, value }) => (type === "error" ? onError(value) : onValue(value)));
    return () => stop(id);
  },
  startTurn: (input: unknown) => ask("turn", [input]),
  fork: (input: unknown) => ask("fork", [input]),
  session: (group: string, method: string, args: unknown[], onEvent: (event: unknown) => void) => {
    const id = open("session", [group, method, args], ({ type, value }) => {
      if (type === "end") waiting.delete(id);
      onEvent(type === "end" ? { type, error: value } : { type, value });
    });
    const act = (action: string, ...values: unknown[]) => ask("act", [id, action, ...values]);
    return {
      reply: (input: unknown) => act("reply", input),
      cancel: () => act("cancel"),
      write: (data: string) => act("write", data),
      resize: (columns: number, rows: number) => act("resize", columns, rows),
      close: () => act("close"),
      detach: () => stop(id),
    };
  },
  restore: () => ipcRenderer.send("interface-page:restore"),
});
