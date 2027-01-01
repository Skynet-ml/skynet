import type {
  ApprovalChoice,
  ApprovalResolvedPayload,
  ChatMode,
  ChatTurn,
  AccountSwitched,
  GoalUpdate,
  InteractionMode,
  PendingApprovalPayload,
  ProviderNotice,
  TodoList,
  ToolEndPayload,
  ToolStartPayload,
  UserInputQuestion,
  UserInputRequestPayload,
  WizardState,
} from "./types";
import { formatMsg, msg } from "@/shared/lib/messages";
import type { ModelParts } from "@/shared/ui/agent/model-parts";
import type { ContextReport } from "@/shared/ui/agent/context-usage";
import type { AgentMessage, AgentRequest, ModelTag, StartStep } from "@/shared/ui/agent/types";
import type { RawExtraRepository, RawWorkspace } from "./chat-workspace";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { readServerSentEvents } from "@/shared/lib/sse";
import {
  answerEngineApproval,
  answerEngineQuestion,
  engineChatOf,
  isEngineTurn,
  joinEngineTurn,
  onEngine,
  runEngineTurn,
  stopEngineSubagent,
  stopEngineTurn,
} from "./engine-turns";
import { CONNECTION_LOST } from "./pending-tool-calls";
import { dispatchGeneralistEvent, parseEventId, type SubagentPatch } from "./stream-events";
import {
  announceWalletChange,
  apiUrl,
  fetchWithAuthRetry,
  getApiAuthAccount,
} from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";

// Resolve lazily — a module-load const races the injected window.__APP_ENV__
// and freezes the build-time localhost fallback. See shared/lib/api.ts.
const apiBase = () => getRuntimeEnv().apiUrl;

/** The agent route on `source`; hosted goes through the linked Mac's proxy. */
function agentUrl(path: string, source: ApiSource): string {
  return source === "hosted" ? apiUrl(path, "hosted") : `${apiBase()}${path}`;
}

export interface GeneralistAgentRequest {
  user_message: string;
  chat_history: ChatTurn[];
  wizard_state: WizardState;
  trust_mode: ChatMode;
  conversation_id?: string | null;
  regenerate?: boolean;
  /** Original text of the user turn this message edits; its stored copy and every later row are replaced. */
  edit_user_text?: string;
  /** How many earlier chat user turns have the same text as the edited one. */
  edit_user_occurrence?: number;
  /** The newest saved message id that the chat showed at the send; the server refuses a view older than a scheduled run. */
  seen_message_id?: number;
  locale?: string;
  /** LiteLLM id of the catalog model to run the turn on; absent = default. */
  model?: string;
  /** Reasoning-effort level for the chosen model; absent = its default. */
  reasoning_effort?: string;
  /** Fast mode for a local CLI model that takes it; the backend drops it elsewhere. */
  fast_mode?: boolean;
  /** The picked values of the local CLI model's own options, by option id. */
  model_options?: Record<string, string | boolean>;
  /** The viewer's IANA zone, so "every day at 9" means the user's 9. */
  timezone?: string;
  /** Ultrafast tier on an OpenRouter model that has it; it wins over fast mode. */
  ultrafast_mode?: boolean;
  /** Let the model call its tools from a script; a CLI host turns on its own code mode instead, if it has one. */
  code_mode?: boolean;
  /** The Chat setting for suggested messages; false starts Claude Code without its own suggestion. */
  prompt_suggestions?: boolean;
  /** The CLI account the user picked for this chat; absent keeps the one the chat uses. */
  cli_account?: string;
  /** Run the Skynet agent's commands on this Mac in the OS sandbox. */
  command_sandbox?: boolean;
  /** The account picks of all CLIs, by provider id, for the subagents on a CLI that does not run the turn. */
  subagent_accounts?: Record<string, string>;
  /** Client-generated id of this turn; `/agent-steer` messages posted with
   *  it are delivered into the running turn. */
  steer_key?: string;
  /** False runs the turn without saving it as a conversation; absent saves it. */
  persist?: boolean;
  /** The summary that stands in for the turns before `chat_history`, after a compaction. */
  compaction_summary?: string | null;
  /** Exact tool names the user allowed for this chat; the backend drops protected ones. */
  chat_allowed_tools?: string[];
  /** Ids of the stored images, video and audio sent with this message. */
  media_ids?: string[];
  /** For each sent document original, the id of its file card (SKY-782). */
  media_cards?: Record<string, string>;
  /** The models this message tags; the chat's agent gives each one its part as a subagent. */
  model_tags?: ModelTag[];
  /** The places in `user_message` that the user did not write, in code points (`partsToWire`). */
  model_parts?: ModelParts;
  /** The repository or folder a new chat works in; the server saves it when the turn creates the chat. */
  workspace?: RawWorkspace;
  /** The environment a new web chat runs in; absent for the user's default one. */
  environment_id?: string;
  /** The MCP servers that are on or off in a chat that the local engine does not have yet. */
  mcp_servers?: Readonly<Record<string, boolean>>;
  /** With `regenerate`, for the local engine: the message on view that this one replaces. */
  shown_user?: { text: string; occurrence: number };
  /** The repositories that the user added to a new web chat's own one. */
  extra_repositories?: RawExtraRepository[];
  /** A local CLI model with `plan_mode`: "plan" makes the CLI write a plan and change nothing. */
  interaction_mode?: InteractionMode;
  /** The turn goes on when this client leaves, and any client of the user can follow it again. Only the web app sends it. */
  detach?: boolean;
  /** Random id of this message. A request that repeats it returns the first turn and starts none. */
  client_turn_id?: string;
}

/** A turn that runs already: follow it from its first event. */
export interface TurnToFollow {
  /** The chat and this window's key of the turn, for a turn of the local chat engine. */
  conversationId?: string;
  steerKey?: string;
  turnId: string;
}

/** Steered messages that the agent read: their ids and joined text, and the places the user did not write. */
export interface SteerApplied {
  ids: string[];
  text: string;
  modelParts?: ModelParts;
  media?: AgentMessage["media"];
  message_id?: number;
}

/** One write of the chat by this turn, so the tab knows which saved state it shows. */
export interface SavedTimes {
  /** The chat's saved time that the write replaced; null for a new chat. */
  updated_from?: string | null;
  /** The chat's saved time after the write. */
  updated_at?: string;
}

interface ConversationMetaPayload extends SavedTimes {
  conversation_id: string;
  title: string;
  /** The saved row of the turn's user message. */
  user_message_id?: number;
  /** The server ran a turn by itself just before this one, and this tab may not show it. */
  after_wake?: boolean;
  /** The id with which a client follows a detached turn again. */
  turn_id?: string;
}

/** Why a detached turn has no more events for this client. */
export interface TurnGone {
  /** The chat, when only the server's answer names it. */
  conversationId?: string;
  /** Whether this client had events of the turn. Its log can start again then. */
  hadEvents: boolean;
}

/** The end of work that a call left running, as the backend saves it on the call's payload. */
export interface BackgroundEndPayload {
  /** The call that started the work. */
  id: string;
  backgroundEnd: string;
  backgroundEndedAt?: number;
  backgroundReason?: string;
  backgroundExitCode?: number;
  /** The command's last output, or the subagent's one-line summary. */
  backgroundOutput?: string;
  /** The subagent's final text. */
  backgroundReport?: string;
}

export interface GeneralistAgentHandlers {
  /** One text or thinking chunk of a subagent, for its own transcript (SKY-1341). */
  onSubagentPatch?: (patch: SubagentPatch) => void;
  /** Reasoning text; `replace` is how many UTF-16 units of earlier reasoning it replaces. */
  onReasoningPatch?: (chunk: string, replace?: number) => void;
  /** A one- or two-sentence label for the turn's `index`-th stretch of reasoning. */
  onThinkingSummary?: (ev: { index: number; text: string }) => void;
  /** What the agent said it will do this turn. */
  onPlan?: (text: string) => void;
  /** Every step of the sandbox start, each time one changes. */
  onStartSteps?: (steps: StartStep[]) => void;
  /** The model is still writing a call to `tool`; its `tool_start` follows once the call runs. */
  onToolPending?: (ev: { tool: string; index?: number }) => void;
  /** More of the `content` argument an artifact call at pending `index` writes (SKY-1059). */
  onToolArgsPatch?: (ev: { index: number; tool: string; chunk: string }) => void;
  /** A new model step started; pending rows with no `tool_start` yet never run. */
  onToolPendingClear?: () => void;
  /** The tools that the agent can call this turn. */
  onToolNames?: (names: string[]) => void;
  onToolStart?: (ev: ToolStartPayload) => void;
  onToolEnd?: (ev: ToolEndPayload) => void;
  /** Work that a call of this or an earlier turn left in the background ended. */
  onBackgroundEnd?: (ev: BackgroundEndPayload) => void;
  /** A subagent waits for free memory on the server, or its wait ended and it starts. */
  onSubagentWaiting?: (ev: { id: string; waiting: boolean }) => void;
  /** New output of a running shell command, for display only; `skipped` marks lost text before `chunk`. */
  onToolOutput?: (ev: { id: string; chunk: string; skipped: boolean }) => void;
  onPendingApproval?: (ev: PendingApprovalPayload) => void;
  onApprovalResolved?: (ev: ApprovalResolvedPayload) => void;
  /** The approval `id` ended unanswered with its turn; its card goes away. */
  onApprovalExpired?: (id: string) => void;
  /**
   * Reply text; `phase` "commentary" is a local CLI's progress text, not the reply. `replace` is
   * how many UTF-16 units of the earlier text `chunk` replaces (a restarted Pi text block).
   */
  onMessagePatch?: (
    chunk: string,
    meta?: { phase?: "commentary" | "final"; parentId?: string; replace?: number },
  ) => void;
  /** A local CLI waits for the user's answers. */
  onUserInputRequest?: (ev: UserInputRequestPayload) => void;
  /** The user-input request `requestId` got its answers or ended; `expired` when it ended with no answer. */
  onUserInputResolved?: (requestId: string, expired: boolean) => void;
  /** The user answered these questions, but the CLI could no longer take the answers. */
  onUserInputUndelivered?: (ev: {
    questions: UserInputQuestion[];
    answers: Record<string, string[]>;
  }) => void;
  /** A local CLI's whole to-do list. */
  onTodoUpdate?: (ev: TodoList) => void;
  /** A turn's `context_usage` report: token use, context window and rows. A `live` one comes mid-turn, with no cost or rows. */
  onContextUsage?: (ev: ContextReport, live?: boolean) => void;
  /** A local CLI condensed its own context. */
  onCliCompaction?: () => void;
  /** A local CLI's retry, rate-limit or other notice. */
  onProviderNotice?: (ev: ProviderNotice) => void;
  /** An agent on this computer asks for something in the chat, or what it asked for has a new state. */
  onAgentRequest?: (ev: AgentRequest) => void;
  /** Prompts a local CLI suggests for the next turn. */
  onPromptSuggestions?: (suggestions: string[]) => void;
  /** A Codex goal changed. */
  onGoalUpdate?: (ev: GoalUpdate) => void;
  /** The reply streamed so far prefaced a tool call and is not the reply. */
  onMessageReset?: () => void;
  /** The CLI's account had no quota left, so the turn runs on another account. */
  onAccountSwitched?: (ev: AccountSwitched) => void;
  onConversationMeta?: (ev: ConversationMetaPayload) => void;
  /** A model title for a new chat; apply it only while its row still shows `cut_title`. */
  onConversationTitle?: (ev: ConversationMetaPayload & { cut_title: string }) => void;
  /** The agent read these steered messages at a step boundary; `text` joins them. */
  onSteerApplied?: (ev: SteerApplied) => void;
  /** The model cannot view these attached files, so they go to it only as references. */
  onMediaNotice?: (referenceIds: string[]) => void;
  onDone: (result: {
    assistant_message: string;
    model: string | null;
    served_model: string | null;
    /** Raw `stats` block; read it with `parseTurnStats`. */
    stats: unknown;
  } & SavedTimes) => void;
  /** The backend started to condense older turns before the reply. */
  onCompactionStart?: (ev: { reason: string; summarizedTurns: number | null }) => void;
  /** The compaction entry: read it with `parseCompaction`. */
  onCompaction?: (raw: unknown) => void;
  /** The summary call failed; the turn runs on without it. `cents` is the failed call's cost. */
  onCompactionError?: (ev: { cents: number | null }) => void;
  /** The turn's final `stats`, sent after `done` when later model calls changed its cost. */
  onTurnStats?: (stats: unknown) => void;
  /** `params` fill the catalog text of `code`; only a refusal inside the stream has them. */
  onError: (message: string, code?: string, params?: Record<string, unknown>) => void;
  /** The request surely did not reach the backend and goes again; null once it connects or gives up. */
  onReconnect?: (progress: ReconnectProgress | null) => void;
  /** The server lets this client follow the turn that runs already; its events come next. */
  onFollow?: () => void;
  /** Whether the next events of a followed turn are older than this client's join, so they only show. */
  onReplay?: (replaying: boolean) => void;
  /**
   * The turn ended, or its events are gone: only the saved chat tells the rest. Nothing comes after it,
   * but an error with the code that it resolves to, when the saved chat could not be shown.
   */
  onGone?: (gone: TurnGone) => Promise<string | null>;
  signal?: AbortSignal;
}

/** Which reconnect the stream is on, as "attempt of maxAttempts". */
export interface ReconnectProgress {
  attempt: number;
  maxAttempts: number;
}

/** Reconnects after the first connection fails, before the turn shows an error. */
export const MAX_RECONNECTS = 5;
// The backend stores the user turn, creates a new chat and starts its paid
// title call before it sends the headers. So a resend is safe only when the
// request surely did not reach the backend. Two cases prove it: the browser was
// already offline before the send, or a 503 came from the edge. A Skynet error
// body (with a `code` or a `detail`) means a Skynet server answered. For
// example, the desktop hosted proxy sends 503 `hosted_link.unreachable` also
// after the hosted backend got the turn. A reset, a 502 or such a 503 shows the
// error and the manual retry.
const RECONNECT_STATUS = 503;

/** True when the browser knows it has no network, so a request sent now cannot leave. */
function offline(): boolean {
  return typeof navigator !== "undefined" && navigator.onLine === false;
}

/** A failed response's error text and the Skynet `detail` and `code` in its body, if any. */
interface ErrorBody {
  detail?: string;
  code?: string;
}

/**
 * Read the `detail` and `code` of a Skynet JSON error body; an edge page gives neither.
 * A `detail` that is not text (a validation error) is no message for the user.
 */
async function readErrorBody(res: Response): Promise<ErrorBody> {
  const text = await res.text().catch(() => "");
  try {
    const body = JSON.parse(text);
    const raw = body?.detail;
    return {
      detail:
        typeof raw === "string"
          ? raw
          : raw != null
            ? formatMsg("auto.features.agent.panel.lib.stream.template.1", { p1: res.status })
            : undefined,
      code: typeof body?.code === "string" ? body.code : undefined,
    };
  } catch {
    return {};
  }
}

/** Tries in a row to reach a detached turn again, before the turn shows an error: about seven minutes. */
export const MAX_REJOINS = 20;
const MAX_REJOIN_DELAY_MS = 30_000;
// The server sends a comment every 15 seconds. A connection that is silent for longer is dead, also when the
// browser did not see it break.
const SILENT_MS = 50_000;

/** The wait before try `attempt` (1-based) to reach a detached turn again. */
export function rejoinDelayMs(attempt: number): number {
  return Math.min(reconnectDelayMs(attempt), MAX_REJOIN_DELAY_MS);
}

/** The wait before reconnect `attempt` (1-based): 0.5 s, then twice as long each time. */
export function reconnectDelayMs(attempt: number): number {
  return 500 * 2 ** (attempt - 1);
}

/** Resolve after `ms`, or early with false when `signal` aborts. With `orOnline` a network that comes back ends the wait. */
function waitUnlessAborted(ms: number, signal: AbortSignal | undefined, orOnline = false): Promise<boolean> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve(false);
    const page = orOnline && typeof window !== "undefined" ? window : null;
    const end = (waited: boolean) => {
      clearTimeout(id);
      signal?.removeEventListener("abort", onAbort);
      page?.removeEventListener("online", onOnline);
      resolve(waited);
    };
    const onAbort = () => end(false);
    const onOnline = () => end(true);
    const id = setTimeout(onOnline, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
    page?.addEventListener("online", onOnline, { once: true });
  });
}

/** What `/compact` sends: the chat window to condense and what to focus on. */
export interface CompactChatRequest {
  chat_history: ChatTurn[];
  compaction_summary?: string | null;
  instructions?: string;
  conversation_id?: string | null;
  model?: string;
  reasoning_effort?: string;
  fast_mode?: boolean;
  ultrafast_mode?: boolean;
}

/**
 * Stream generalist-agent events via SSE. `source` "hosted" runs the turn on
 * the linked web account; `req.conversation_id` is then that account's id.
 * A turn that detaches, or that runs already, is followed to its end over every lost connection.
 */
export function streamGeneralistAgent(
  req: GeneralistAgentRequest | TurnToFollow,
  handlers: GeneralistAgentHandlers,
  source: ApiSource = "local",
): Promise<void> {
  if ("turnId" in req) {
    const { conversationId, steerKey, turnId } = req;
    return conversationId && steerKey && onEngine(source, conversationId)
      ? joinEngineTurn(steerKey, conversationId, turnId, handlers)
      : followTurn(null, turnId, handlers, source);
  }
  // An empty account means "not known" (ASK_ACCOUNT). The backend would take the default one,
  // which the user did not choose, so the turn stops here and Retry works after a pick.
  if (req.cli_account === "") {
    handlers.onError?.(msg("cli_accounts.unknown"));
    return Promise.resolve();
  }
  if (onEngine(source, req.conversation_id, req.model)) return runEngineTurn(req, handlers);
  if (req.detach) return followTurn(req, null, handlers, source);
  return streamAgentRoute("/optimizations/generalist-agent", req, handlers, source);
}

/** Condense a chat's older turns now (`/compact`); the events are the turn's compaction events. */
export function streamCompaction(
  req: CompactChatRequest,
  handlers: GeneralistAgentHandlers,
  source: ApiSource = "local",
): Promise<void> {
  return streamAgentRoute("/optimizations/generalist-agent/compact", req, handlers, source);
}

/** Pass the bytes on, and call `onSilent` when none come for SILENT_MS. */
function watched(body: ReadableStream<Uint8Array>, onSilent: () => void): ReadableStream<Uint8Array> {
  const reader = body.getReader();
  return new ReadableStream({
    async pull(controller) {
      const timer = setTimeout(onSilent, SILENT_MS);
      try {
        const { value, done } = await reader.read();
        if (done) controller.close();
        else controller.enqueue(value);
      } finally {
        clearTimeout(timer);
      }
    },
    cancel: (reason) => reader.cancel(reason),
  });
}

/**
 * Follow a detached turn to its end. `req` starts it, or `followed` runs already.
 *
 * The contract is in the backend's `turn_events.py`. The turn goes on without this client, so a lost
 * connection only joins it again after the last event. Before the first event the client does not know
 * the turn, so it sends the same request again: its `client_turn_id` starts no second turn. After the
 * first event it never sends the request again.
 */
async function followTurn(
  req: GeneralistAgentRequest | null,
  followed: string | null,
  handlers: GeneralistAgentHandlers,
  source: ApiSource,
): Promise<void> {
  const { signal } = handlers;
  const account = getApiAuthAccount();
  let turnId = followed;
  let last: { log: string; n: number } | null = null;
  // `done` or `error` ends the turn once. The title and the cost can still follow, until `turn_end`.
  let finished = false;
  let over = false;
  // The log is another one than before, so its events do not go on from the last one.
  let newLog = false;
  // A server that does not know detached turns sends events without an id. No request can go on after them.
  let plain = false;
  let replayUntil = 0;
  let failures = 0;
  let noticed = false;
  let connection = new AbortController();
  const leave = () => connection.abort();
  signal?.addEventListener("abort", leave);

  const lost = (code = CONNECTION_LOST) => {
    if (finished) return;
    // Without any event the server was not reached at all.
    const text = last ? "auto.features.agent.panel.lib.stream.literal.3" : "auto.features.agent.panel.lib.stream.literal.1";
    handlers.onError(msg(text), code);
  };
  const gone = async (conversationId?: string) => {
    if (finished) return;
    const hadEvents = last !== null;
    const code = await handlers.onGone?.({ hadEvents, ...(conversationId ? { conversationId } : {}) });
    if (code) lost(code);
  };
  const processEvent = ({ event, data, id }: { event: string; data: Record<string, unknown>; id?: string }) => {
    if (over || newLog || signal?.aborted) return;
    if (event === "turn_replay") {
      // A repeated request also gets the first events, but nobody on this page saw them.
      if (followed && !last) replayUntil = Number(data.last) || 0;
      if (replayUntil) handlers.onReplay?.(true);
      return;
    }
    const at = parseEventId(id);
    if (at) {
      if (last && last.log !== at.log) {
        newLog = true;
        connection.abort();
        return;
      }
      if (last && at.n <= last.n) return;
      last = at;
      failures = 0;
      if (replayUntil && at.n > replayUntil) {
        replayUntil = 0;
        handlers.onReplay?.(false);
      }
    } else plain = true;
    if (event === "turn_end") {
      over = true;
      return;
    }
    if (event === "conversation_meta" && typeof data.turn_id === "string") turnId = data.turn_id;
    if (event === "done" || event === "error") {
      if (finished) return;
      finished = true;
    }
    dispatchGeneralistEvent(handlers, event, data, () => msg("auto.features.agent.panel.lib.stream.literal.2"));
    if (event === "turn_billed") announceWalletChange();
  };
  const connect = (): Promise<Response> => {
    const at = last ? `?last_event_id=${last.log}:${last.n}` : "";
    return turnId || !req
      ? fetchWithAuthRetry(
          agentUrl(`/optimizations/generalist-agent/turns/${encodeURIComponent(turnId ?? "")}/events${at}`, source),
          { method: "GET", headers: { Accept: "text/event-stream" }, signal: connection.signal },
        )
      : fetchWithAuthRetry(agentUrl("/optimizations/generalist-agent", source), {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
          body: JSON.stringify(req),
          signal: connection.signal,
        });
  };

  try {
    while (!signal?.aborted) {
      if (failures > 0) {
        if (failures > MAX_REJOINS) return lost();
        if (!finished) handlers.onReconnect?.({ attempt: failures, maxAttempts: MAX_REJOINS });
        noticed = !finished;
        if (!(await waitUnlessAborted(rejoinDelayMs(failures), signal, true))) return;
        // Never send one user's message as another user.
        if (account !== getApiAuthAccount()) return lost();
      }
      failures += 1;
      connection = new AbortController();
      const joining = turnId !== null;
      let since = Date.now();
      let answered = false;
      const offlineBeforeSend = offline();
      try {
        const res = await connect();
        answered = true;
        if (signal?.aborted) return;
        if (!res.ok || !res.body) {
          if (joining) {
            // A 401 stays after the session was renewed. Any other refusal is about this turn.
            if (res.status === 401) return lost();
            if (res.status >= 400 && res.status < 500 && res.status !== 429) return await gone();
            continue;
          }
          const { detail, code } = await readErrorBody(res);
          // An edge page says nothing about the turn. A Skynet server says why it refused it.
          if (res.status > 500 && detail === undefined && code === undefined) continue;
          handlers.onError(
            detail ?? formatMsg("auto.features.agent.panel.lib.stream.template.1", { p1: res.status }),
            code,
          );
          return;
        }
        since = Date.now();
        if (noticed) handlers.onReconnect?.(null);
        noticed = false;
        if (res.headers.get("Content-Type")?.includes("application/json")) {
          // The request is a repeated one, and nobody can follow its first turn.
          const first = (await res.json()) as { conversation_id?: string };
          return await gone(first.conversation_id);
        }
        if (followed && !last) handlers.onFollow?.();
        await readServerSentEvents(watched(res.body, () => connection.abort()), processEvent);
      } catch {
        // The connection broke, or it was silent for too long.
      }
      if (signal?.aborted) return;
      // A turn that another tab stopped has no `done` or `error`, and the saved chat shows how it ended.
      if (over) return await gone();
      // A first request that fails at once with the network up shows the error and the manual retry, as in the
      // Mac app. That retry keeps the message's id, so it takes the turn if the server started one.
      if (!answered && !joining && failures === 1 && !last && !offlineBeforeSend && !offline()) return lost();
      if (newLog) return await gone();
      if (plain) return lost();
      // Only the chat's owner gets the id of a turn. The same request again could start a second turn here, when the
      // message was edited or deleted meanwhile, so an editor reads the saved chat.
      if (last && turnId === null) return await gone();
      // A quiet turn sends no event for a long time, so a connection that held counts as a success too.
      if (Date.now() - since > MAX_REJOIN_DELAY_MS) failures = 0;
    }
  } finally {
    signal?.removeEventListener("abort", leave);
    connection.abort();
    if (noticed) handlers.onReconnect?.(null);
    // The turn is debited as it ends on the server.
    announceWalletChange();
  }
}

async function streamAgentRoute(
  path: string,
  req: object,
  handlers: GeneralistAgentHandlers,
  source: ApiSource,
): Promise<void> {
  let res: Response;
  let error: ErrorBody | undefined;
  const account = getApiAuthAccount();
  for (let attempt = 0; ; attempt++) {
    if (attempt > 0) {
      handlers.onReconnect?.({ attempt, maxAttempts: MAX_RECONNECTS });
      if (!(await waitUnlessAborted(reconnectDelayMs(attempt), handlers.signal))) {
        handlers.onReconnect?.(null);
        return;
      }
      // Never repeat one user's turn as another user.
      if (account !== getApiAuthAccount()) {
        handlers.onReconnect?.(null);
        handlers.onError(msg("auto.features.agent.panel.lib.stream.literal.1"));
        return;
      }
    }
    const last = attempt === MAX_RECONNECTS;
    // Read before the send: a drop after the send can come after the backend got the turn.
    const offlineBeforeSend = offline();
    try {
      res = await fetchWithAuthRetry(agentUrl(path, source), {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        },
        body: JSON.stringify(req),
        signal: handlers.signal,
      });
    } catch (err) {
      if ((err as Error)?.name === "AbortError") {
        if (attempt > 0) handlers.onReconnect?.(null);
        return;
      }
      if (!last && offlineBeforeSend) continue;
      if (attempt > 0) handlers.onReconnect?.(null);
      handlers.onError(msg("auto.features.agent.panel.lib.stream.literal.1"));
      return;
    }
    if (res.status === RECONNECT_STATUS && !last) {
      const body = await readErrorBody(res);
      if (body.code === undefined && body.detail === undefined) continue;
      error = body;
    }
    if (attempt > 0) handlers.onReconnect?.(null);
    break;
  }
  if (error || !res.ok || !res.body) {
    const { detail, code } = error ?? (await readErrorBody(res));
    handlers.onError(
      detail ?? formatMsg("auto.features.agent.panel.lib.stream.template.1", { p1: res.status }),
      code,
    );
    return;
  }
  // `done` or `error` ends the turn once. Whatever ends the stream after that changes nothing.
  let finished = false;
  const processEvent = ({ event, data }: { event: string; data: Record<string, unknown> }) => {
    if (event === "done" || event === "error") {
      if (finished) return;
      finished = true;
    }
    dispatchGeneralistEvent(handlers, event, data, () =>
      msg("auto.features.agent.panel.lib.stream.literal.2"),
    );
    // The stream can stay open for the chat title after the turn. The server
    // sends ``turn_billed`` once the debit ran, so the balance needs no wait.
    if (event === "turn_billed") announceWalletChange();
  };
  try {
    await readServerSentEvents(res.body, processEvent);
    // A clean close without either event says nothing about the turn, so its end is unknown.
    if (!finished && !handlers.signal?.aborted) {
      handlers.onError(msg("auto.features.agent.panel.lib.stream.literal.3"), CONNECTION_LOST);
    }
  } catch (err) {
    if (!finished && (err as Error)?.name !== "AbortError") {
      handlers.onError(
        err instanceof Error ? err.message : msg("auto.features.agent.panel.lib.stream.literal.3"),
        CONNECTION_LOST,
      );
    }
  } finally {
    // The turn is debited as its stream closes on the server.
    announceWalletChange();
  }
}

/** Resolve a pending approval via the companion confirm endpoint. */
export async function confirmGeneralistApproval(
  callId: string,
  approved: boolean,
  source: ApiSource = "local",
  choice: ApprovalChoice = {},
): Promise<boolean> {
  if (engineChatOf(callId)) return answerEngineApproval(callId, approved, choice);
  let res: Response;
  try {
    res = await fetchWithAuthRetry(agentUrl("/optimizations/generalist-agent/confirm", source), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        call_id: callId,
        approved,
        ...(choice.scope && choice.scope !== "once" ? { scope: choice.scope } : {}),
        ...(choice.note ? { note: choice.note } : {}),
      }),
    });
  } catch {
    return false;
  }
  if (!res.ok) return false;
  const data = (await res.json().catch(() => ({ resolved: false }))) as { resolved?: boolean };
  return Boolean(data.resolved);
}

/**
 * Stop one subagent of a chat turn, as T3's `stopSubagent`. `cancelled` is a confirmed stop;
 * `ended` means the subagent ended before the stop reached it; `unknown` means nothing runs under
 * the id; `failed` means the stop did not happen. With the chat's own id (not its key) it also
 * stops work that a call left running.
 */
export async function stopCliSubagent(
  callId: string,
  source: ApiSource = "local",
  conversationId?: string,
): Promise<"cancelled" | "ended" | "unknown" | "failed"> {
  const engineChat = engineChatOf(callId) ?? (onEngine(source, conversationId) ? conversationId : null);
  if (engineChat) return stopEngineSubagent(callId, engineChat);
  try {
    const res = await fetchWithAuthRetry(
      agentUrl("/optimizations/generalist-agent/subagent-stop", source),
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ call_id: callId, ...(conversationId ? { conversation_id: conversationId } : {}) }),
      },
    );
    if (res.status === 404) return "unknown";
    if (!res.ok) return "failed";
    const body = (await res.json().catch(() => null)) as { outcome?: unknown } | null;
    return body?.outcome === "cancelled" ? "cancelled" : "ended";
  } catch {
    return "failed";
  }
}

/**
 * Tell the server that the user stopped the turn. A stream that only closes looks like a closed
 * app or a lost network, so the turn's open work would be saved as lost and not as stopped.
 * A `detached` turn ends only by this call, so it goes again until the server has it.
 */
export async function stopTurn(steerKey: string, source: ApiSource = "local", detached = false): Promise<void> {
  if (isEngineTurn(steerKey)) return stopEngineTurn(steerKey);
  const account = getApiAuthAccount();
  for (let attempt = 1; ; attempt++) {
    try {
      const res = await fetchWithAuthRetry(agentUrl("/optimizations/generalist-agent/stop", source), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ steer_key: steerKey }),
      });
      if (res.status < 500 && res.status !== 429) return;
    } catch {
      // Without `detached` the caller closes the stream next, which ends the turn too.
    }
    if (!detached || attempt > MAX_REJOINS) return;
    await waitUnlessAborted(rejoinDelayMs(attempt), undefined, true);
    if (account !== getApiAuthAccount()) return;
  }
}

/** The composer options a draft's CLI starts with; they must match the first turn's. */
export type CliPrewarmRequest = Pick<
  GeneralistAgentRequest,
  | "trust_mode"
  | "reasoning_effort"
  | "fast_mode"
  | "interaction_mode"
  | "code_mode"
  | "prompt_suggestions"
  | "cli_account"
> & { model: string };

/**
 * Start a new chat's CLI while the user writes the first message, as Claude
 * Desktop does for a draft. A failure only means the first turn starts cold.
 */
export async function prewarmHostCli(body: CliPrewarmRequest): Promise<void> {
  if (body.cli_account === "") return;
  try {
    await fetchWithAuthRetry(`${apiBase()}/local/cli-usage/prewarm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    // Nothing to do: the turn starts its own CLI.
  }
}

/**
 * Send the user's answers to a local CLI's questions. `gone`: the CLI no longer
 * waits for them. `failed`: the answers may not have arrived. A lost response asks
 * once more: the server takes the same answers for one request id only once.
 * `attachments` holds the stored files of each answer, by question id.
 */
export async function submitUserInput(
  requestId: string,
  answers: Record<string, string[]>,
  source: ApiSource = "local",
  attachments: Record<string, string[]> = {},
): Promise<"sent" | "gone" | "failed"> {
  if (engineChatOf(requestId)) return answerEngineQuestion(requestId, answers, attachments);
  const body = JSON.stringify({
    call_id: requestId,
    answers,
    ...(Object.keys(attachments).length ? { attachments } : {}),
  });
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const res = await fetchWithAuthRetry(
        agentUrl("/optimizations/generalist-agent/input", source),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body,
          // Outlives a closed tab. A browser refuses it for a body over 64 KB.
          keepalive: body.length < 16_000,
        },
      );
      if (res.ok) return "sent";
      if (res.status === 404) return "gone";
      if (res.status < 500) return "failed";
    } catch {
      // The answers may have arrived all the same.
    }
  }
  return "failed";
}
