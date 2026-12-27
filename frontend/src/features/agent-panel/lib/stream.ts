import type {
  ApprovalChoice,
  ApprovalResolvedPayload,
  ChatMode,
  ChatTurn,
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
import type { ModelTag, StartStep } from "@/shared/ui/agent/types";
import type { RawExtraRepository, RawWorkspace } from "./chat-workspace";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { readServerSentEvents } from "@/shared/lib/sse";
import { CONNECTION_LOST } from "./pending-tool-calls";
import { dispatchGeneralistEvent, type SubagentPatch } from "./stream-events";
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
  /** The viewer's IANA zone, so "every day at 9" means the user's 9. */
  timezone?: string;
  /** Ultrafast tier on an OpenRouter model that has it; it wins over fast mode. */
  ultrafast_mode?: boolean;
  /** Let the model call its tools from a script; a CLI host turns on its own code mode instead, if it has one. */
  code_mode?: boolean;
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
  /** The repositories that the user added to a new web chat's own one. */
  extra_repositories?: RawExtraRepository[];
  /** A local CLI model with `plan_mode`: "plan" makes the CLI write a plan and change nothing. */
  interaction_mode?: InteractionMode;
}

/** Steered messages that the agent read: their ids and joined text, and the places the user did not write. */
export interface SteerApplied {
  ids: string[];
  text: string;
  modelParts?: ModelParts;
  message_id?: number;
  /** The paired phone that sent the message. */
  from_device?: string;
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
  /** The paired phone that sent the turn's user message. */
  from_device?: string;
  /** The server ran a turn by itself just before this one, and this tab may not show it. */
  after_wake?: boolean;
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
  /**
   * The user-input request `requestId` got its answers or ended; `expired` when it ended with no answer.
   * `answeredBy` is the phone that gave the answers; none when this desk did.
   */
  onUserInputResolved?: (requestId: string, expired: boolean, answeredBy?: string) => void;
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
  /** Prompts a local CLI suggests for the next turn. */
  onPromptSuggestions?: (suggestions: string[]) => void;
  /** A Codex goal changed. */
  onGoalUpdate?: (ev: GoalUpdate) => void;
  /** The reply streamed so far prefaced a tool call and is not the reply. */
  onMessageReset?: () => void;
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

/** The wait before reconnect `attempt` (1-based): 0.5 s, then twice as long each time. */
export function reconnectDelayMs(attempt: number): number {
  return 500 * 2 ** (attempt - 1);
}

/** Resolve after `ms`, or early with false when `signal` aborts. */
function waitUnlessAborted(ms: number, signal: AbortSignal | undefined): Promise<boolean> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve(false);
    const id = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve(true);
    }, ms);
    const onAbort = () => {
      clearTimeout(id);
      resolve(false);
    };
    signal?.addEventListener("abort", onAbort, { once: true });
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
 */
export function streamGeneralistAgent(
  req: GeneralistAgentRequest,
  handlers: GeneralistAgentHandlers,
  source: ApiSource = "local",
): Promise<void> {
  // An empty account means "not known" (ASK_ACCOUNT). The backend would take the default one,
  // which the user did not choose, so the turn stops here and Retry works after a pick.
  if (req.cli_account === "") {
    handlers.onError?.(msg("cli_accounts.unknown"));
    return Promise.resolve();
  }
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

/** Resolve a pending approval via the companion confirm endpoint. `answered`: a phone answered it first. */
export async function confirmGeneralistApproval(
  callId: string,
  approved: boolean,
  source: ApiSource = "local",
  choice: ApprovalChoice = {},
): Promise<boolean | "answered"> {
  let res: Response;
  try {
    res = await fetchWithAuthRetry(agentUrl("/optimizations/generalist-agent/confirm", source), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        call_id: callId,
        approved,
        ...(choice.scope === "conversation" || choice.scope === "cancel" ? { scope: choice.scope } : {}),
        ...(choice.note ? { note: choice.note } : {}),
      }),
    });
  } catch {
    return false;
  }
  if (!res.ok) return false;
  const data = (await res.json().catch(() => ({}))) as { resolved?: boolean };
  return data.resolved === false ? "answered" : Boolean(data.resolved);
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
 */
export async function stopTurn(steerKey: string, source: ApiSource = "local"): Promise<void> {
  try {
    await fetchWithAuthRetry(agentUrl("/optimizations/generalist-agent/stop", source), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ steer_key: steerKey }),
    });
  } catch {
    // The caller closes the stream next, which ends the turn too.
  }
}

/** The composer options a draft's CLI starts with; they must match the first turn's. */
export type CliPrewarmRequest = Pick<
  GeneralistAgentRequest,
  "trust_mode" | "reasoning_effort" | "fast_mode" | "interaction_mode" | "code_mode" | "cli_account"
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
 * waits for them. `answered`: a phone answered first. `failed`: the answers may not have arrived. A lost response asks
 * once more: the server takes the same answers for one request id only once.
 */
export async function submitUserInput(
  requestId: string,
  answers: Record<string, string[]>,
  source: ApiSource = "local",
): Promise<"sent" | "gone" | "answered" | "failed"> {
  const body = JSON.stringify({ call_id: requestId, answers });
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
      if (res.status === 409) return "answered";
      if (res.status < 500) return "failed";
    } catch {
      // The answers may have arrived all the same.
    }
  }
  return "failed";
}
