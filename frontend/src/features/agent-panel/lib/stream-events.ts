// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { parseStoredModelParts } from "./stored-model-tags.ts";
import type { GeneralistAgentHandlers, SavedTimes } from "./stream";
import type {
  PullRequestApproval,
  ApprovalKind,
  ApprovalOffer,
  FileChange,
  ProviderNotice,
  ScheduleApproval,
  SchedulePlan,
  UserInputQuestion,
} from "./types";
import type { AgentRequest, TodoList, TodoStep } from "@/shared/ui/agent/types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { parseStartSteps } from "./start-steps.ts";
import type {
  ContextCountMethod,
  ContextItem,
  ContextReport,
  ContextRowReport,
} from "@/shared/ui/agent/context-usage";

// The turn that ran when each chat was last read, by the chat's key.
const runningTurns = new Map<string, string>();

/** Note the turn that a chat's saved copy names as running; null when none runs. */
export function noteRunningTurn(chat: string, turnId: string | null): void {
  if (turnId) runningTurns.set(chat, turnId);
  else runningTurns.delete(chat);
}

/** The turn that ran when the chat was last read, or null. */
export function runningTurn(chat: string): string | null {
  return runningTurns.get(chat) ?? null;
}

/** Read an SSE id `<log_id>:<n>` of a turn that writes a log, or null. */
export function parseEventId(id: string | undefined): { log: string; n: number } | null {
  const [, log, n] = /^([0-9a-f]{16}):(\d{1,12})$/.exec(id ?? "") ?? [];
  return log && n ? { log, n: Number(n) } : null;
}

/** True when `value` is the auto-review's `{denied: true}` block. */
function isDenial(value: unknown): value is { denied: true } {
  return typeof value === "object" && value !== null && (value as { denied?: unknown }).denied === true;
}

const APPROVAL_KINDS: readonly string[] = [
  "command",
  "file_change",
  "file_read",
  "mcp_tool",
  "other",
];

/** True when `value` names what a local CLI's approval asks for. */
function isApprovalKind(value: unknown): value is ApprovalKind {
  return typeof value === "string" && APPROVAL_KINDS.includes(value);
}

const APPROVAL_OFFERS: readonly string[] = ["accept", "accept_for_session", "accept_always", "decline", "cancel"];

/** The known answers a local CLI offers, or undefined when it names none. */
function offers(value: unknown): ApprovalOffer[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const known = value.filter((v): v is ApprovalOffer => typeof v === "string" && APPROVAL_OFFERS.includes(v));
  return known.length ? known : undefined;
}

/** What a schedule will run and when, or undefined when a part is missing: the card never guesses a rule. */
function schedulePlan(fields: Record<string, unknown>): SchedulePlan | undefined {
  const { kind, rule } = fields;
  const prompt = text(fields.prompt);
  const seconds = num(fields.interval_seconds);
  const known =
    kind === "once" ||
    kind === "self_paced" ||
    (kind === "interval" && seconds !== null) ||
    (kind === "calendar" && typeof rule === "object" && rule !== null);
  if (!known || !prompt) return undefined;
  return {
    kind,
    interval_seconds: seconds,
    rule: (rule as SchedulePlan["rule"]) ?? null,
    timezone: text(fields.timezone) ?? "UTC",
    next_at: text(fields.next_at) ?? null,
    target: fields.target === "new_chat" ? "new_chat" : "chat",
    prompt,
  };
}

/** The schedule an approval is about, or undefined when the server names none. */
function scheduleApproval(value: unknown): ScheduleApproval | undefined {
  if (typeof value !== "object" || value === null) return undefined;
  const fields = value as Record<string, unknown>;
  const mode = text(fields.trust_mode);
  return mode
    ? {
        title: text(fields.title) ?? null,
        chat_title: text(fields.chat_title) ?? null,
        this_chat: fields.this_chat === true,
        trust_mode: mode,
        plan: schedulePlan(fields),
      }
    : undefined;
}

/** A non-empty string, else undefined. */
function text(value: unknown): string | undefined {
  return typeof value === "string" && value ? value : undefined;
}

/** The saved times of the turn's write, when the server names them. */
function savedTimes(data: Record<string, unknown>): SavedTimes {
  const at = text(data.updated_at);
  return at ? { updated_from: text(data.updated_from) ?? null, updated_at: at } : {};
}

/** A finite number, else null. */
function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** A positive whole number, else 0. */
function count(value: unknown): number {
  return Number.isInteger(value) && (value as number) > 0 ? (value as number) : 0;
}

/** The array in `value`, or an empty one. */
function list(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

/** The object in `value`, or an empty one. */
function record(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
}

/** The files a `tool_end` changed; entries without a path drop out. */
function fileChanges(value: unknown): FileChange[] {
  return list(value).flatMap((raw) => {
    const item = record(raw);
    const path = text(item.path);
    if (!path) return [];
    const oldPath = text(item.old_path);
    return [
      {
        path,
        change: String(item.change ?? "modify"),
        diff: String(item.diff ?? ""),
        ...(oldPath ? { oldPath } : {}),
      },
    ];
  });
}

/** The questions of a `user_input_request`; a question without an id drops out, one without text keeps "". */
function inputQuestions(value: unknown): UserInputQuestion[] {
  return list(value).flatMap((raw) => {
    const item = record(raw);
    const id = text(item.id);
    const question = text(item.question) ?? "";
    const link = text(item.link) ?? "";
    const cap = Number.isInteger(item.max_selections) ? Number(item.max_selections) : 0;
    if (!id) return [];
    const options = list(item.options).flatMap((opt) => {
      const o = record(opt);
      const label = text(o.label);
      return label ? [{ label, description: String(o.description ?? "") }] : [];
    });
    return [
      {
        id,
        question,
        header: String(item.header ?? ""),
        options,
        multiSelect: item.multi_select === true,
        ...(cap > 0 ? { maxSelections: cap } : {}),
        ...(item.optional === true ? { optional: true } : {}),
        ...(item.skippable === true ? { skippable: true } : {}),
        ...(item.confirm === true ? { confirm: true } : {}),
        ...(/^https?:\/\//i.test(link) ? { link } : {}),
      },
    ];
  });
}

const TODO_STATUSES: readonly string[] = ["pending", "in_progress", "completed"];

/** The steps of a `todo_update`; an unknown status reads as pending. */
function todoSteps(value: unknown): TodoStep[] {
  return list(value).flatMap((raw) => {
    const item = record(raw);
    const step = text(item.step);
    if (!step) return [];
    const status = TODO_STATUSES.includes(String(item.status))
      ? (item.status as TodoStep["status"])
      : "pending";
    const activeForm = text(item.active_form);
    return [activeForm ? { step, status, activeForm } : { step, status }];
  });
}

/** A `context_usage` event's rows; a row without an id or a token count drops out. */
function contextRows(value: unknown): ContextRowReport[] {
  return list(value).flatMap((raw) => {
    const item = record(raw);
    const id = text(item.id);
    const tokens = num(item.tokens);
    if (!id || tokens === null || tokens < 0) return [];
    const items = contextItems(item.items);
    return [items.length ? { id, tokens, items } : { id, tokens }];
  });
}

/** What a row holds. An empty name is the sum of the items the backend left out. */
function contextItems(value: unknown): ContextItem[] {
  return list(value).flatMap((raw) => {
    const item = record(raw);
    const tokens = num(item.tokens);
    if (typeof item.name !== "string" || tokens === null || tokens < 0) return [];
    const source = text(item.source);
    return [source ? { name: item.name, tokens, source } : { name: item.name, tokens }];
  });
}

const COUNT_METHODS: readonly unknown[] = ["vendor", "tokenizer", "estimate", "cli"];

/** A `context_usage` event's numbers. */
function contextUsage(data: Record<string, unknown>): ContextReport {
  const report: ContextReport = {
    usedTokens: num(data.used_tokens),
    contextWindow: num(data.context_window),
    inputTokens: num(data.input_tokens),
    cachedInputTokens: num(data.cached_input_tokens),
    outputTokens: num(data.output_tokens),
    costUsd: num(data.cost_usd),
  };
  // The popover's fields come only when the route sends them; a route
  // without a split sends no rows, and the popover shows its total only.
  const threshold = num(data.auto_compact_threshold);
  const buffer = num(data.buffer_tokens);
  if (threshold != null) report.autoCompactThreshold = threshold;
  if (buffer != null) report.bufferTokens = buffer;
  if (Array.isArray(data.rows)) report.rows = contextRows(data.rows);
  const countMethod = data.count_method ?? data.countMethod;
  if (COUNT_METHODS.includes(countMethod)) report.countMethod = countMethod as ContextCountMethod;
  return report;
}

const REQUEST_KINDS: readonly unknown[] = ["secret", "link", "handoff", "feedback", "chat"] satisfies Array<AgentRequest["kind"]>;

/** An `agent_request`, or null for a kind that this version cannot show. */
function agentRequest(value: unknown): AgentRequest | null {
  const data = record(value);
  return text(data.id) && text(data.chat_id) && REQUEST_KINDS.includes(data.kind) ? (data as unknown as AgentRequest) : null;
}

/** The requests of a turn with one more, or with the newer state of one. */
export function withRequest(requests: readonly AgentRequest[] | undefined, request: AgentRequest): AgentRequest[] {
  const known = requests?.some(({ id }) => id === request.id);
  return known ? requests!.map((each) => (each.id === request.id ? request : each)) : [...(requests ?? []), request];
}

/** A stored turn's requests. */
export function storedRequests(raw: unknown): AgentRequest[] | undefined {
  const requests = list(raw).flatMap((item) => agentRequest(item) ?? []);
  return requests.length ? requests : undefined;
}

/** Skynet's own notices that a live turn sends with no text. The client words them by their kind. */
const OWN_NOTICES = new Set(["session_restarted", "approval_ended"]);

/** A `provider_notice`; an unknown level reads as info. */
function providerNotice(data: Record<string, unknown>): ProviderNotice {
  const level = data.level === "warning" || data.level === "error" ? data.level : "info";
  const { chat_id: chatId, provider_thread_id: providerThreadId, server, requested } = record(data.mcp_sign_in);
  const signIn = [chatId, providerThreadId, server].every((part) => typeof part === "string" && part)
    ? { mcpSignIn: { chatId, providerThreadId, server, requested: requested === true } as ProviderNotice["mcpSignIn"] }
    : {};
  return {
    level,
    kind: String(data.kind ?? ""),
    message: String(data.message ?? ""),
    retryInS: num(data.retry_in_s),
    ...signIn,
    ...(data.wake === true ? { wake: true } : {}),
  };
}

/**
 * A stored turn's notices, with the arrival time `at` that places each among the turn's calls.
 * Skynet's own notices are stored with no text: `words` gives it in the viewer's language, by kind.
 */
export function storedNotices(raw: unknown, words: Record<string, string>): ProviderNotice[] | undefined {
  const notices = list(raw).flatMap((item) => {
    const data = record(item);
    const notice = providerNotice(data);
    const at = num(data.at);
    const message = notice.message || words[notice.kind] || "";
    return message ? [{ ...notice, message, ...(at !== null ? { at } : {}) }] : [];
  });
  return notices.length ? notices : undefined;
}

/** A stored turn's last to-do list. A list with no step is one that the agent cleared, so it stays. */
export function storedTodos(raw: unknown): TodoList | undefined {
  const data = record(raw);
  if (!Array.isArray(data.steps)) return undefined;
  return {
    explanation: String(data.explanation ?? ""),
    steps: todoSteps(data.steps),
    ...(data.cut_short === true ? { cutShort: true } : {}),
  };
}

/** One text or thinking chunk of a subagent, for its own transcript (SKY-1341). */
export interface SubagentPatch {
  /** The subagent call's id. */
  parentId: string;
  kind: "text" | "thinking";
  chunk: string;
  /** UTF-16 units of the earlier text that the chunk replaces. */
  replace: number;
}

/**
 * Route one generalist-agent SSE event to its handler.
 *
 * Kept free of runtime imports so the unit-test runner can load it.
 */
export function dispatchGeneralistEvent(
  handlers: GeneralistAgentHandlers,
  event: string,
  data: Record<string, unknown>,
  unknownError: () => string,
): void {
  switch (event) {
    case "reasoning_patch": {
      const replace = count(data.replace);
      const parentId = text(data.parent_id);
      // A subagent's thinking belongs to its own transcript, never to the main chat's thinking.
      if (parentId) {
        handlers.onSubagentPatch?.({ parentId, kind: "thinking", chunk: String(data.chunk ?? ""), replace });
        break;
      }
      if (replace) handlers.onReasoningPatch?.(String(data.chunk ?? ""), replace);
      else handlers.onReasoningPatch?.(String(data.chunk ?? ""));
      break;
    }
    case "thinking_summary": {
      const text = String(data.text ?? "").trim();
      if (typeof data.index === "number" && text)
        handlers.onThinkingSummary?.({ index: data.index, text });
      break;
    }
    case "plan": {
      const text = String(data.text ?? "").trim();
      if (text) handlers.onPlan?.(text);
      break;
    }
    case "start_steps": {
      const steps = parseStartSteps(data.steps);
      if (steps.length) handlers.onStartSteps?.(steps);
      break;
    }
    case "tool_pending": {
      const tool = String(data.tool ?? "");
      if (tool)
        handlers.onToolPending?.(typeof data.index === "number" ? { tool, index: data.index } : { tool });
      break;
    }
    case "tool_args_patch": {
      const chunk = String(data.chunk ?? "");
      if (typeof data.index === "number" && chunk)
        handlers.onToolArgsPatch?.({ index: data.index, tool: String(data.tool ?? ""), chunk });
      break;
    }
    case "tool_pending_clear":
      handlers.onToolPendingClear?.();
      break;
    // What the agent can call, so its text can show each name as a tool.
    case "tool_names":
      handlers.onToolNames?.(list(data.names).map(String));
      break;
    case "tool_start": {
      const kind = text(data.kind);
      const parentId = text(data.parent_id);
      handlers.onToolStart?.({
        id: String(data.id ?? ""),
        tool: String(data.tool ?? ""),
        reason: String(data.reason ?? ""),
        arguments: (data.arguments as Record<string, unknown>) ?? {},
        ...(kind ? { kind } : {}),
        ...(parentId ? { parentId } : {}),
        ...(typeof data.stoppable === "boolean" ? { stoppable: data.stoppable } : {}),
        ...(text(data.native_id) ? { nativeId: text(data.native_id) } : {}),
      });
      break;
    }
    case "tool_end": {
      const changes = fileChanges(data.changes);
      const exitCode = num(data.exit_code);
      handlers.onToolEnd?.({
        id: String(data.id ?? ""),
        tool: String(data.tool ?? ""),
        status: String(data.status ?? "ok"),
        result: data.result,
        ...(data.own === true ? { own: true } : {}),
        ...(text(data.native_id) ? { nativeId: text(data.native_id) } : {}),
        ...(changes.length ? { changes } : {}),
        ...(exitCode !== null ? { exitCode } : {}),
        ...(Array.isArray(data.media) && data.media.length ? { media: data.media } : {}),
        ...(data.background === true ? { background: true } : {}),
        ...(data.outcome && typeof data.outcome === "object" ? { outcome: data.outcome } : {}),
        ...(data.stoppable === false ? { stoppable: false } : {}),
        ...(text(data.startFailure) ? { startFailure: text(data.startFailure) } : {}),
        ...(data.visual === "html" || data.visual === "app" ? { visual: data.visual } : {}),
      });
      break;
    }
    case "tool_output": {
      const id = String(data.id ?? "");
      const chunk = String(data.chunk ?? "");
      if (id && chunk) handlers.onToolOutput?.({ id, chunk, skipped: data.skipped === true });
      break;
    }
    // The status text is written in the server's language, not the viewer's;
    // the panel words its own status from tool_start and tool_end instead.
    case "status_patch":
      break;
    case "pending_approval":
      handlers.onPendingApproval?.({
        id: String(data.id ?? ""),
        tool: String(data.tool ?? ""),
        arguments: (data.arguments as Record<string, unknown>) ?? {},
        ...(data.exact_numbers && typeof data.exact_numbers === "object"
          ? { exact_numbers: data.exact_numbers as Record<string, string> }
          : {}),
        ...(data.chat_rule === true ? { chat_rule: true } : {}),
        ...(data.comment === true ? { comment: true } : {}),
        ...(isDenial(data.auto_review)
          ? { auto_review: { denied: true as const } }
          : {}),
        ...(isApprovalKind(data.kind) ? { kind: data.kind } : {}),
        ...(typeof data.title === "string" && data.title ? { title: data.title } : {}),
        ...(typeof data.detail === "string" && data.detail ? { detail: data.detail } : {}),
        ...(data.pull_request && typeof data.pull_request === "object"
          ? { pull_request: data.pull_request as PullRequestApproval }
          : {}),
        ...(text(data.reason) ? { reason: text(data.reason) } : {}),
        ...(data.session_scope === false ? { session_scope: false } : {}),
        ...(text(data.session_warning) ? { session_warning: text(data.session_warning) } : {}),
        ...(offers(data.options) ? { options: offers(data.options) } : {}),
        ...(text(data.parent_id) ? { parentId: text(data.parent_id) } : {}),
        ...(scheduleApproval(data.schedule) ? { schedule: scheduleApproval(data.schedule) } : {}),
      });
      break;
    case "approval_resolved":
      handlers.onApprovalResolved?.({
        id: String(data.id ?? ""),
        tool: String(data.tool ?? ""),
        approved: Boolean(data.approved),
        ...(data.scope === "conversation" ? { scope: "conversation" as const } : {}),
        ...(typeof data.note === "string" && data.note ? { note: data.note } : {}),
        ...(data.auto_review_denied === true ? { auto_review_denied: true } : {}),
      });
      break;
    case "approval_expired": {
      const id = text(data.id);
      if (id) handlers.onApprovalExpired?.(id);
      break;
    }
    case "message_patch": {
      const phase = data.phase === "commentary" || data.phase === "final" ? data.phase : undefined;
      const parentId = text(data.parent_id);
      const chunk = String(data.chunk ?? "");
      const replace = count(data.replace);
      if (parentId) handlers.onSubagentPatch?.({ parentId, kind: "text", chunk, replace });
      if (phase || parentId || replace)
        handlers.onMessagePatch?.(chunk, {
          ...(phase ? { phase } : {}),
          ...(parentId ? { parentId } : {}),
          ...(replace ? { replace } : {}),
        });
      else handlers.onMessagePatch?.(chunk);
      break;
    }
    case "user_input_request": {
      const requestId = text(data.request_id);
      const questions = inputQuestions(data.questions);
      const parentId = text(data.parent_id);
      if (requestId && questions.length)
        handlers.onUserInputRequest?.({ requestId, questions, ...(parentId ? { parentId } : {}) });
      break;
    }
    case "user_input_resolved": {
      const requestId = text(data.request_id);
      if (requestId) handlers.onUserInputResolved?.(requestId, data.expired === true);
      break;
    }
    case "user_input_undelivered": {
      const questions = inputQuestions(data.questions);
      const answers = Object.fromEntries(
        Object.entries(record(data.answers)).map(([id, values]) => [
          id,
          list(values).filter((v): v is string => typeof v === "string"),
        ]),
      );
      if (questions.length) handlers.onUserInputUndelivered?.({ questions, answers });
      break;
    }
    case "todo_update":
      handlers.onTodoUpdate?.({
        explanation: String(data.explanation ?? ""),
        // A list the CLI removed leaves the panel, as an empty one does.
        steps: data.status === "superseded" ? [] : todoSteps(data.steps),
      });
      break;
    case "context_usage":
      if (data.live === true) handlers.onContextUsage?.(contextUsage(data), true);
      else handlers.onContextUsage?.(contextUsage(data));
      break;
    case "provider_notice": {
      const notice = providerNotice(data);
      if (notice.message || OWN_NOTICES.has(notice.kind)) handlers.onProviderNotice?.(notice);
      break;
    }
    case "agent_request": {
      const request = agentRequest(data);
      if (request) handlers.onAgentRequest?.(request);
      break;
    }
    case "prompt_suggestions": {
      const suggestions = list(data.suggestions).flatMap((s) => {
        const value = text(s)?.trim();
        return value ? [value] : [];
      });
      handlers.onPromptSuggestions?.(suggestions);
      break;
    }
    case "goal_update": {
      // A cleared goal comes with an empty objective; it must still replace the old goal line.
      const objective = data.objective;
      if (typeof objective === "string") handlers.onGoalUpdate?.({ objective, status: String(data.status ?? "") });
      break;
    }
    case "subagent_waiting":
      if (data.id) handlers.onSubagentWaiting?.({ id: String(data.id), waiting: data.waiting === true });
      break;
    case "background_end":
      if (data.id && data.backgroundEnd) {
        handlers.onBackgroundEnd?.({
          id: String(data.id),
          backgroundEnd: String(data.backgroundEnd),
          ...(typeof data.backgroundEndedAt === "number" ? { backgroundEndedAt: data.backgroundEndedAt } : {}),
          ...(text(data.backgroundReason) ? { backgroundReason: text(data.backgroundReason) } : {}),
          ...(typeof data.backgroundExitCode === "number" ? { backgroundExitCode: data.backgroundExitCode } : {}),
          ...(text(data.backgroundOutput) ? { backgroundOutput: text(data.backgroundOutput) } : {}),
          ...(text(data.backgroundReport) ? { backgroundReport: text(data.backgroundReport) } : {}),
        });
      }
      break;
    case "message_reset":
      handlers.onMessageReset?.();
      break;
    case "account_switched": {
      const provider = text(data.provider);
      const to = text(data.to);
      if (provider && to) handlers.onAccountSwitched?.({ provider, to });
      break;
    }
    case "media_notice": {
      const ids = Array.isArray(data.reference_ids) ? data.reference_ids.map(String) : [];
      if (ids.length) handlers.onMediaNotice?.(ids);
      break;
    }
    case "steer_applied":
      handlers.onSteerApplied?.({
        ids: Array.isArray(data.ids) ? data.ids.map(String) : [],
        text: String(data.text ?? ""),
        modelParts: parseStoredModelParts(String(data.text ?? ""), data.model_parts),
        ...(Array.isArray(data.media) ? { media: data.media } : {}),
        ...(typeof data.message_id === "number" ? { message_id: data.message_id } : {}),
      });
      break;
    case "conversation_meta":
      handlers.onConversationMeta?.({
        conversation_id: String(data.conversation_id ?? ""),
        title: String(data.title ?? ""),
        ...(typeof data.user_message_id === "number" ? { user_message_id: data.user_message_id } : {}),
        ...(data.after_wake === true ? { after_wake: true } : {}),
        ...(typeof data.turn_id === "string" ? { turn_id: data.turn_id } : {}),
        ...savedTimes(data),
      });
      break;
    case "conversation_title":
      handlers.onConversationTitle?.({
        conversation_id: String(data.conversation_id ?? ""),
        title: String(data.title ?? ""),
        cut_title: String(data.cut_title ?? ""),
      });
      break;
    case "done": {
      const rawModel = data.model;
      const rawServed = data.served_model;
      handlers.onDone({
        assistant_message: String(data.assistant_message ?? ""),
        model: typeof rawModel === "string" && rawModel.length > 0 ? rawModel : null,
        served_model: typeof rawServed === "string" && rawServed.length > 0 ? rawServed : null,
        stats: data.stats ?? null,
        ...savedTimes(data),
      });
      break;
    }
    case "compaction_start":
      handlers.onCompactionStart?.({
        reason: String(data.reason ?? "threshold"),
        summarizedTurns:
          typeof data.summarized_turns === "number" && data.summarized_turns >= 0
            ? data.summarized_turns
            : null,
      });
      break;
    case "compaction":
      // A local CLI condensed its own context: no Skynet summary entry to store.
      if (data.source === "cli") handlers.onCliCompaction?.();
      else handlers.onCompaction?.(data);
      break;
    case "compaction_error":
      handlers.onCompactionError?.({
        cents: typeof data.cents === "number" && Number.isFinite(data.cents) ? data.cents : null,
      });
      break;
    case "turn_stats":
      if (data.stats) handlers.onTurnStats?.(data.stats);
      break;
    case "error":
      handlers.onError(
        String(data.error ?? unknownError()),
        typeof data.code === "string" ? data.code : undefined,
        data.params && typeof data.params === "object"
          ? (data.params as Record<string, unknown>)
          : undefined,
      );
      break;
  }
}
