/** Calls the local chat engine through Skynet's own backend. The browser never sees the engine's address or token. */
import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import type { InteractionMode, McpSwitches, ModelChoice, PermissionMode, SendInput, Workspace } from "../types";

const FIRST_WAIT_MS = 500;
const LONGEST_WAIT_MS = 15_000;

/** `code` is a `LocalChatErrorCode`, or the code of Skynet's backend for a request that it refused itself. */
export class EngineError extends Error {
  readonly code: string;
  /** Machine-readable. `off` and `failed` with the code `disconnected` mean that the engine does not come back by itself. */
  readonly reason: string | undefined;

  constructor(code: string, message: string, reason?: string) {
    super(message);
    this.name = "EngineError";
    this.code = code;
    this.reason = reason;
  }
}

interface ErrorBody {
  code?: string | null;
  message?: string | null;
  reason?: string | null;
  /** The text of an error that Skynet's backend made before the call reached the engine. */
  detail?: unknown;
}

function errorFrom(body: ErrorBody | null): EngineError {
  const text = body?.message ?? (typeof body?.detail === "string" ? body.detail : null);
  return new EngineError(body?.code ?? "internal", text ?? msg("auto.shared.lib.api.literal.1"), body?.reason ?? undefined);
}

function asEngineError(error: unknown): EngineError {
  if (error instanceof EngineError) return error;
  // `fetch` and a broken body give a TypeError without a code.
  return new EngineError("disconnected", msg("auto.shared.lib.api.literal.1"));
}

async function post(path: string, body: unknown, signal?: AbortSignal): Promise<Response> {
  let response: Response;
  try {
    response = await fetchWithAuthRetry(apiUrl(`/local/engine/${path}`, "local"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal,
    });
  } catch (error) {
    throw asEngineError(error);
  }
  if (!response.ok) throw errorFrom((await response.json().catch(() => null)) as ErrorBody | null);
  return response;
}

const methodPath = (group: string, method: string) => `v1/${encodeURIComponent(group)}/${encodeURIComponent(method)}`;

/** Calls one method of `LocalChat`, for example `engineCall<void>("turns", "stop", chatId)`. */
export async function engineCall<T>(group: string, method: string, ...args: unknown[]): Promise<T> {
  const response = await post(methodPath(group, method), { args });
  return ((await response.json()) as { result: T }).result;
}

type Line =
  | { type: "error"; error: ErrorBody }
  | { type: "session"; id: string }
  | { type: "value"; value: unknown }
  | { type: "heartbeat" | "snapshot" | "frame" | "chat" | "connection" };

/** Gives each line of a streamed answer. An error line ends it with an `EngineError`. */
async function readLines(response: Response, onLine: (line: Line) => void): Promise<void> {
  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let pending = "";
  for (;;) {
    const { done, value } = await reader.read().catch((error: unknown) => {
      throw asEngineError(error);
    });
    if (done) return;
    const parts = (pending + decoder.decode(value, { stream: true })).split("\n");
    pending = parts.pop()!;
    for (const part of parts) {
      const line = JSON.parse(part) as Line;
      if (line.type === "error") throw errorFrom(line.error);
      if (line.type !== "heartbeat") onLine(line);
    }
  }
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener("abort", () => {
      clearTimeout(timer);
      resolve();
    }, { once: true });
  });
}

/**
 * Follows a streamed method: `stream.open` (a `ChatUpdate` each time), `threads.watch`, `providers.watch`,
 * `worktrees.watchSetup` and `suggestions.watch` (the full new value each time). Call the result to stop.
 *
 * After a `disconnected` error it opens the stream again by itself, and the first value then replaces all before it.
 * It stops after any other error, and when the engine is off or failed.
 */
export function engineWatch<T>(
  group: string,
  method: string,
  args: readonly unknown[],
  onValue: (value: T) => void,
  onError: (error: EngineError) => void,
): () => void {
  const controller = new AbortController();
  const { signal } = controller;
  void (async () => {
    let wait = FIRST_WAIT_MS;
    while (!signal.aborted) {
      let failure: EngineError;
      try {
        const response = await post(methodPath(group, method), { args }, signal);
        await readLines(response, (line) => {
          if (signal.aborted) return;
          wait = FIRST_WAIT_MS;
          onValue((line.type === "value" ? line.value : line) as T);
        });
        failure = asEngineError(null);
      } catch (error) {
        if (signal.aborted) return;
        // An error in the caller's own `onValue` is a bug, not a lost connection.
        if (!(error instanceof EngineError)) {
          controller.abort();
          throw error;
        }
        failure = error;
      }
      if (signal.aborted) return;
      onError(failure);
      if (failure.code !== "disconnected" || failure.reason === "off" || failure.reason === "failed") return;
      await sleep(wait, signal);
      wait = Math.min(wait * 2, LONGEST_WAIT_MS);
    }
  })();
  return () => controller.abort();
}

/** `end` is the last event. It has an error when the session did not end by itself. */
export type EngineSessionEvent<T> =
  | { readonly type: "value"; readonly value: T }
  | { readonly type: "end"; readonly error: EngineError | null };

export interface EngineSession {
  /** Sign-in only: answers the current step. */
  reply(input: unknown): Promise<void>;
  /** Sign-in only: stops it. */
  cancel(): Promise<void>;
  /** Terminal only: types the text. The order of the calls stays. */
  write(data: string): Promise<void>;
  /** Terminal only. */
  resize(columns: number, rows: number): Promise<void>;
  /** Terminal only: ends the shell. */
  close(): Promise<void>;
  /** Stops listening. A shell keeps running; a sign-in stops. */
  detach(): void;
}

/** Opens `providers.signIn` or `terminal.open`. A call on the result waits until the session is open. */
export function openEngineSession<T = unknown>(
  group: string,
  method: string,
  args: readonly unknown[],
  onEvent: (event: EngineSessionEvent<T>) => void,
): EngineSession {
  const controller = new AbortController();
  const { signal } = controller;
  const opened = Promise.withResolvers<string>();
  // The `end` event already reports it, so a session that nobody calls gives no unhandled error.
  opened.promise.catch(() => {});
  void (async () => {
    let error: EngineError | null = null;
    try {
      const response = await post(methodPath(group, method), { args }, signal);
      await readLines(response, (line) => {
        if (line.type === "session") opened.resolve(line.id);
        else if (line.type === "value" && !signal.aborted) onEvent({ type: "value", value: line.value as T });
      });
    } catch (caught) {
      error = asEngineError(caught);
    }
    opened.reject(error ?? asEngineError(null));
    if (!signal.aborted) onEvent({ type: "end", error });
  })();

  // One request at a time: two quick key presses could otherwise arrive in the wrong order.
  let last: Promise<unknown> = Promise.resolve();
  const send = (action: string, ...values: unknown[]): Promise<void> => {
    const call = last.then(async () => {
      const id = await opened.promise;
      await post(`sessions/${encodeURIComponent(id)}/${action}`, { args: values });
    });
    last = call.catch(() => {});
    return call;
  };
  return {
    reply: (input) => send("reply", input),
    cancel: () => send("cancel"),
    write: (data) => send("write", data),
    resize: (columns, rows) => send("resize", columns, rows),
    close: () => send("close"),
    detach: () => controller.abort(),
  };
}

/** One message of the user. The backend creates the chat when it does not exist, and adds Skynet's tools. */
export interface EngineTurnInput {
  readonly chatId: string;
  readonly messageId: string;
  readonly text: string;
  readonly model: ModelChoice;
  readonly permissionMode: PermissionMode;
  readonly interactionMode?: InteractionMode;
  readonly folder: string;
  readonly workspace?: Workspace;
  readonly title: string;
  /** `data` is base64. */
  readonly attachments?: ReadonlyArray<{ readonly name: string; readonly mimeType: string; readonly data: string }>;
  readonly delivery?: SendInput["delivery"];
  /** The MCP servers that are on or off in a new chat. A chat of the engine has its own. */
  readonly mcpServers?: McpSwitches;
  /** The form of the setup screen that sends the message. */
  readonly wizardState?: object;
  /** The language and time zone of the screen. */
  readonly locale?: string;
  readonly timezone?: string;
  /** The remote repository of a new chat, which the engine does not know. */
  readonly repository?: { readonly repo_provider: string; readonly repository: string; readonly repo_branch: string | null };
}

/** Starts a turn and gives the chat id. */
export async function startEngineTurn(input: EngineTurnInput): Promise<string> {
  const response = await post("turns", input);
  return ((await response.json()) as { chatId: string }).chatId;
}

/** Copies a chat up to a turn, or all of it. The backend adds Skynet's tools. */
export interface EngineForkInput {
  readonly chatId: string;
  readonly newChatId: string;
  readonly afterTurnId?: string;
  readonly title?: string;
  readonly workspace?: Workspace;
  readonly sideChat?: boolean;
}

/** Forks a chat and gives the new chat. */
export async function forkEngineChat<T>(input: EngineForkInput): Promise<T> {
  const response = await post("fork", input);
  return ((await response.json()) as { result: T }).result;
}

export interface EngineMcpServers {
  readonly servers: Array<{ name: string; on: boolean }>;
  readonly chat: McpSwitches;
  readonly folder: McpSwitches;
}

/** Reads the user's MCP servers that a chat can switch, and the switches of the chat and its folder. */
export async function engineMcpServers(input: {
  readonly chatId?: string;
  readonly account: string;
  readonly permissionMode: PermissionMode;
  readonly folder: string;
}): Promise<EngineMcpServers> {
  const response = await post("mcp-servers", input);
  return ((await response.json()) as { result: EngineMcpServers }).result;
}

export interface EngineStatus {
  readonly state: "off" | "starting" | "ready" | "failed";
  readonly message: string | null;
}

/** Reads whether the engine runs. */
export async function engineStatus(): Promise<EngineStatus> {
  let response: Response;
  try {
    response = await fetchWithAuthRetry(apiUrl("/local/engine/status", "local"), {});
  } catch (error) {
    throw asEngineError(error);
  }
  if (!response.ok) throw errorFrom((await response.json().catch(() => null)) as ErrorBody | null);
  return (await response.json()) as EngineStatus;
}
