/**
 * Turns T3's stored state into chat-stream frames.
 * It compares the new state with what it already sent, so a replayed or repeated T3 event
 * cannot send a frame twice. A new instance gives the frames for the whole history.
 */
import { agentRequest, type RequestItem } from "./agent-request.ts";
import type { ChatStreamEvents, ChatStreamFrame, FileChange, ToolStatus } from "./chat-stream.ts";
import { unknownKind } from "./ids.ts";
import { offeredApprovalOptions } from "./approvals.ts";
import { backgroundEnd, leftRunning, outlivedItsTurn } from "./background.ts";
import { goalChange, goalOf, type ChatGoal } from "./goal.ts";
import { serverName } from "./mcp.ts";
import {
  DateTime,
  deriveLatestContextWindowSnapshot,
  derivePendingThreadRequests,
  htmlRenderFromToolItem,
  keptProviderTurns,
  latestProviderTurnForAttempt,
  latestProviderTurnTokenUsage,
  mcpAppFromToolItem,
  turnItemNeedsDetailFetch,
  turnItemOutputText,
  type T3Projection,
  type T3TurnItem,
} from "./t3.ts";

export interface TurnFrame {
  readonly turnId: string | null;
  readonly frame: ChatStreamFrame;
}

type ToolItem = Extract<T3TurnItem, { type: "command_execution" | "file_change" | "file_search" | "web_search" | "dynamic_tool" | "subagent" }>;
type ToolStart = Pick<ChatStreamEvents["tool_start"], "tool" | "arguments" | "reason"> & { readonly kind: string };
type Push = (frame: ChatStreamFrame) => void;
type Requests = ReturnType<typeof derivePendingThreadRequests>;

interface Sent {
  /** The row of the projection that was handled last. */
  item: T3TurnItem;
  text: string;
  buffer: string | undefined;
  tool: ToolStart | undefined;
  started: boolean;
  ended: boolean;
  /** Its turn ended without it. The end then comes as `background_end`. */
  background: boolean;
}

const ENDED: ReadonlySet<string> = new Set(["completed", "failed", "cancelled", "interrupted"] satisfies ReadonlyArray<T3TurnItem["status"]>);

const APPROVAL_KINDS = {
  command: "command",
  "file-read": "file_read",
  "file-change": "file_change",
  "mcp-elicitation": "mcp_tool",
  permission: "other",
} as const satisfies Record<Requests["approvals"][number]["requestKind"], string>;

export class FrameBuilder {
  readonly #items = new Map<string, Sent>();
  /** Skynet's UI joins all text of one buffer, and `replace` counts in the joined text. */
  readonly #buffers = new Map<string, Map<string, string>>();
  readonly #requests = new Map<string, { readonly kind: "approval" | "question"; readonly tool: string; readonly turnId: string | null }>();
  readonly #endedRuns = new Set<string>();
  #usageOf: readonly [unknown, unknown] | undefined;
  #usage = "";
  #goal: ChatGoal | null = null;
  #runs: T3Projection["runs"] = [];
  #plans: T3Projection["plans"] = [];
  #chatId = "";
  /** The runs since the user's last message, and the tasks and chats that each run started. */
  #block = new Set<string>();
  readonly #launched = new Map<string, string>();

  /** T3 sends some rows without their body. A tool call needs it for its arguments and again for its result. */
  needsDetails(projection: T3Projection): ReadonlyArray<string> {
    return projection.visibleTurnItems.flatMap(({ item }) => {
      const sent = this.#items.get(item.id);
      if (sent?.item === item || !turnItemNeedsDetailFetch(item)) return [];
      const start = !sent?.started && (item.type === "dynamic_tool" || item.type === "subagent");
      const end = !sent?.ended && ENDED.has(item.status) && item.type !== "checkpoint" && item.type !== "notification";
      return start || end || item.type === "reasoning" ? [item.id] : [];
    });
  }

  /** Commands whose live output can be followed. */
  runningCommands(): ReadonlyArray<string> {
    return [...this.#items.values()].filter(({ item }) => item.type === "command_execution" && item.status === "running").map(({ item }) => item.id);
  }

  next(projection: T3Projection, details: ReadonlyMap<string, T3TurnItem> = new Map()): ReadonlyArray<TurnFrame> {
    const out: TurnFrame[] = [];
    this.#runs = projection.runs;
    const newPlans = this.#plans !== projection.plans;
    this.#plans = projection.plans;
    this.#chatId = projection.thread.id;
    for (const { item: row, visibility } of projection.visibleTurnItems) {
      let sent = this.#items.get(row.id);
      // T3 keeps the time of a step in the plan, not in the item. An ended turn gets no new list:
      // it would replace the list of a later turn.
      const newTimes = newPlans && row.type === "todo_list" && !(row.runId && this.#endedRuns.has(row.runId));
      if (sent?.item === row && !newTimes) continue;
      if (!sent) this.#items.set(row.id, (sent = { item: row, text: "", buffer: undefined, tool: undefined, started: false, ended: false, background: false }));
      sent.item = row;
      if (row.type === "user_message" && row.runId && !this.#block.has(row.runId)) this.#block = new Set([row.runId]);
      if (row.type === "subagent" && row.runId) for (const id of [row.subagentId, row.childThreadId]) if (id && !this.#launched.has(id)) this.#launched.set(id, row.runId);
      this.#item(details.get(row.id) ?? row, visibility === "local", sent, (frame) => out.push({ turnId: row.runId, frame }));
    }
    this.#pending(projection, out);
    this.#context(projection, out);
    const goal = goalChange(this.#goal, goalOf(projection));
    this.#goal = goalOf(projection);
    if (goal) out.push({ turnId: latestStarted(projection), frame: { event: "goal_update", data: goal } });
    for (const run of projection.runs) this.#run(projection, run, (frame) => out.push({ turnId: run.id, frame }));
    return out;
  }

  /** New live output of a command. A `replace` holds the last part of the output so far. */
  output(itemId: string, update: { readonly kind: "replace" | "append"; readonly text: string; readonly truncated: boolean }): TurnFrame | undefined {
    const sent = this.#items.get(itemId);
    if (!sent?.started || sent.ended) return undefined;
    const whole = update.kind === "replace" && !update.truncated && update.text.startsWith(sent.text);
    const chunk = whole ? update.text.slice(sent.text.length) : update.text;
    const skipped = update.kind === "replace" && !whole && update.text !== sent.text;
    if (update.kind === "replace" && !whole && !skipped) return undefined;
    sent.text = update.kind === "append" ? sent.text + update.text : update.text;
    if (!chunk) return undefined;
    return { turnId: sent.item.runId, frame: { event: "tool_output", data: { id: itemId, chunk, ...(skipped ? { skipped: true } : {}) } } };
  }

  #run(projection: T3Projection, run: T3Projection["runs"][number], push: Push): void {
    if (this.#endedRuns.has(run.id)) return;
    // The UI takes a call that is open at the end of its turn for a lost one.
    if (run.status === "completed" || run.status === "failed" || run.status === "interrupted" || run.status === "cancelled") this.#leaveRunning(projection, run, push);
    switch (run.status) {
      case "preparing":
      case "queued":
      case "starting":
      case "running":
      case "waiting":
        return;
      case "completed": {
        const usage = latestProviderTurnForAttempt(projection.providerTurns, run.activeAttemptId)?.turnTokenUsage;
        push({
          event: "done",
          data: {
            model: run.modelSelection.model,
            stats: {
              input_tokens: usage?.inputTokens ?? null,
              output_tokens: usage?.outputTokens ?? null,
              ...(usage?.cachedInputTokens !== undefined ? { cached_input_tokens: usage.cachedInputTokens } : {}),
              ...(usage?.reasoningTokens !== undefined ? { reasoning_tokens: usage.reasoningTokens } : {}),
              cents: null,
              duration_ms: run.startedAt && run.completedAt ? DateTime.toEpochMillis(run.completedAt) - DateTime.toEpochMillis(run.startedAt) : 0,
            },
          },
        });
        break;
      }
      case "failed": {
        const failure = projection.turnItems.findLast((item) => item.runId === run.id && item.type === "error");
        push({ event: "error", data: failure?.type === "error" ? { error: failure.failure.message, code: failure.failure.class } : {} });
        break;
      }
      case "interrupted":
      case "cancelled":
      case "rolled_back":
        break;
      default:
        unknownKind("turn status", run.status);
        return;
    }
    this.#endedRuns.add(run.id);
    push({ event: "turn_end", data: {} });
  }

  #item(item: T3TurnItem, own: boolean, sent: Sent, push: Push): void {
    const parent = item.parentItemId ? { parent_id: item.parentItemId } : {};
    const notice = (kind: string, message: string, level: "info" | "warning" | "error" = "info", more: Pick<ChatStreamEvents["provider_notice"], "mcp_sign_in"> = {}) => {
      if (!sent.started) push({ event: "provider_notice", data: { level, kind, message, ...more } });
      sent.started = true;
    };
    switch (item.type) {
      case "assistant_message": {
        const phase = item.phase === "commentary" ? "commentary" : item.phase === "final_answer" ? "final" : undefined;
        const buffer = `${item.runId}|${item.parentItemId ?? (phase === "commentary" ? "commentary" : "reply")}`;
        // T3 can learn the phase late. The text then leaves one buffer and joins the other.
        if (sent.buffer !== undefined && sent.buffer !== buffer) {
          const patch = this.#patch(sent.buffer, item.id, "");
          const old = sent.buffer.endsWith("|commentary") ? ({ phase: "commentary" } as const) : {};
          if (patch) push({ event: "message_patch", data: { ...patch, ...old, ...parent } });
        }
        sent.buffer = buffer;
        const patch = this.#patch(buffer, item.id, item.text);
        if (patch) push({ event: "message_patch", data: { ...patch, ...(phase ? { phase } : {}), ...parent } });
        return;
      }
      case "reasoning": {
        const patch = this.#patch(`${item.runId}|reasoning|${item.parentItemId ?? ""}`, item.id, item.text);
        if (patch) push({ event: "reasoning_patch", data: { ...patch, ...parent } });
        sent.ended = ENDED.has(item.status);
        return;
      }
      case "proposed_plan":
        if (item.markdown !== sent.text) push({ event: "plan", data: { text: (sent.text = item.markdown) } });
        return;
      case "todo_list": {
        const plan = this.#plans.find(({ id }) => id === item.planId);
        const planned = plan?.kind === "todo_list" ? plan.steps : [];
        const data = {
          explanation: item.explanation ?? "",
          steps: item.steps.map(({ id, text, status }) => {
            const ms = planned.find((step) => step.id === id && step.text === text)?.durationMs;
            return { step: text, status: status === "running" ? ("in_progress" as const) : status, ...(ms === undefined ? {} : { duration_ms: ms }) };
          }),
          status: item.status,
        };
        const text = JSON.stringify(data);
        if (text !== sent.text) push({ event: "todo_update", data });
        sent.text = text;
        return;
      }
      case "command_execution":
        return this.#tool(item, sent, push, { tool: "shell", kind: "command", arguments: { command: item.input }, reason: item.title ?? "" });
      case "file_change":
        return this.#tool(item, sent, push, { tool: "edit", kind: "file_change", arguments: { path: item.fileName }, reason: item.title ?? item.fileName });
      case "file_search":
        return this.#tool(item, sent, push, { tool: "search", kind: "file_read", arguments: { pattern: item.pattern ?? "" }, reason: item.title ?? "" });
      case "web_search":
        return this.#tool(item, sent, push, { tool: "web_search", kind: "web_search", arguments: { query: (item.patterns ?? []).join("\n") }, reason: item.title ?? "" });
      case "dynamic_tool": {
        const tool = dottedName(item.toolName ?? "tool", this.#chatId);
        return this.#tool(item, sent, push, { tool, kind: isMcpTool(tool) ? "mcp_tool" : "other", arguments: asRecord(item.input), reason: item.title ?? "" });
      }
      case "subagent":
        return this.#tool(item, sent, push, { tool: "subagent", kind: "subagent", arguments: { prompt: item.prompt }, reason: item.title ?? "" });
      case "system_notice":
        return notice("notice", item.message, item.level ?? "info", item.mcpSignIn && item.providerThreadId
          ? { mcp_sign_in: { chat_id: item.threadId, provider_thread_id: item.providerThreadId, server: item.mcpSignIn.server, requested: item.mcpSignIn.requested === true } }
          : {});
      case "error":
        return notice(item.failure.class, item.failure.message, "error");
      case "compaction":
        if (!sent.started) push({ event: "compaction_start", data: { reason: item.title ?? "", source: "cli" } });
        sent.started = true;
        if (sent.ended || !ENDED.has(item.status)) return;
        sent.ended = true;
        push({
          event: "compaction",
          data: {
            summary: item.summary ?? "",
            source: "cli",
            ...(item.beforeTokenCount !== undefined ? { tokens_before: item.beforeTokenCount } : {}),
            ...(item.afterTokenCount !== undefined ? { tokens_after: item.afterTokenCount } : {}),
          },
        });
        return;
      case "notification":
        if (!sent.started) push({ event: "provider_notice", data: { level: "info", kind: "notification", message: item.summary, ...(this.#continuesBlock(item) ? { wake: true } : {}) } });
        sent.started = true;
        return;
      case "run_interrupt_result":
        return notice("interrupted", item.message);
      case "handoff":
        return notice("handoff", `The chat continues with ${item.toModel ?? item.toProviderInstanceId}.`);
      case "fork":
        return notice("fork", "A new chat was split off here.");
      // Chat frames are stored and shown, so the answer never passes through them: `requests` takes it.
      case "secret_request":
      case "link_request":
      case "handoff_request":
      case "feedback_request":
      case "thread_created":
        return this.#request(item, own, sent, push);
      // Not frames. The snapshot holds user messages and checkpoints, `#pending` sends both requests,
      // and an interrupt request always gets a `run_interrupt_result`.
      case "user_message":
      case "checkpoint":
      case "approval_request":
      case "user_input_request":
      case "run_interrupt_request":
        return;
      default:
        if (!sent.started) notice("unknown", `This version of Skynet cannot show an entry of the type "${unknownKind("chat entry", item)}".`, "warning");
    }
  }

  /** T3's rule for the turn that a notice starts: it joins the turns whose work woke the agent. */
  #continuesBlock({ runId, outcome, source, sourceRunId }: Extract<T3TurnItem, { type: "notification" }>): boolean {
    if (!runId || this.#block.has(runId)) return false;
    const inBlock = (id: string | null | undefined) => this.#block.has(this.#launched.get(id ?? "") ?? "");
    const ended = outcome !== "updated" && outcome !== "unknown";
    const joins =
      (source.kind === "monitor" && this.#block.size > 0) ||
      (source.kind === "delegated_task" && ended && source.taskIds.length > 0 && source.taskIds.every(inBlock)) ||
      (source.kind === "subagent" && ended && (sourceRunId ? this.#block.has(sourceRunId) : inBlock(source.childThreadId)));
    this.#block = new Set(joins ? [...this.#block, runId] : [runId]);
    return joins;
  }

  #request(item: RequestItem, own: boolean, sent: Sent, push: Push): void {
    const data = agentRequest(item, this.#chatId, own);
    const text = JSON.stringify(data);
    if (text === sent.text) return;
    sent.text = text;
    push({ event: "agent_request", data });
  }

  /** Changes one text and gives the patch for the joined text of its buffer. */
  #patch(buffer: string, itemId: string, text: string): { readonly chunk: string; readonly replace?: number } | undefined {
    let texts = this.#buffers.get(buffer);
    if (!texts) this.#buffers.set(buffer, (texts = new Map()));
    if ((texts.get(itemId) ?? "") === text) return undefined;
    const old = joined(texts);
    if (text) texts.set(itemId, text);
    else texts.delete(itemId);
    return textPatch(old, joined(texts));
  }

  /** Says of each call that is still open that it goes on in the background. */
  #leaveRunning(projection: T3Projection, run: T3Projection["runs"][number], push: Push): void {
    for (const itemId of leftRunning(projection, run)) {
      const sent = this.#items.get(itemId);
      if (sent?.started && !sent.ended && !sent.background) this.#toBackground(sent.item as ToolItem, sent, push);
    }
  }

  #toBackground(item: ToolItem, sent: Sent, push: Push): void {
    sent.background = true;
    push({
      event: "tool_end",
      data: {
        id: item.id,
        tool: ownCall(sent.tool!.tool, sent.tool!.arguments, this.#chatId)?.tool ?? sent.tool!.tool,
        status: "ok",
        result: ENDED.has(item.status) ? "" : toolResult(item),
        background: true,
        // T3 can stop one subagent. It has no call that stops one command.
        stoppable: item.type === "subagent",
        ...(item.parentItemId ? { parent_id: item.parentItemId } : {}),
      },
    });
  }

  #tool(item: ToolItem, sent: Sent, push: Push, start: ToolStart): void {
    const parent = item.parentItemId ? { parent_id: item.parentItemId } : {};
    if (!sent.started) {
      sent.tool = start;
      // OpenCode shows a call before the model wrote its arguments. The UI takes them from the start only.
      if (item.status === "pending" && !Object.values(start.arguments ?? {}).some((value) => value !== undefined && value !== "")) return;
      sent.started = true;
      const { tool, arguments: args, ...rest } = start;
      const own = ownCall(tool, args, this.#chatId);
      const nativeId = item.nativeItemRef?.nativeId;
      push({ event: "tool_start", data: { id: item.id, ...(own ? { ...own, reason: start.reason, ...(nativeId ? { native_id: nativeId } : {}) } : { tool, arguments: args, ...rest, native: true }), ...parent } });
    }
    const status = toolStatus(item.status);
    if (sent.ended || !status) return;
    if (!sent.background && outlivedItsTurn(item, this.#runs.find((run) => run.id === item.runId))) this.#toBackground(item, sent, push);
    sent.ended = true;
    if (sent.background) {
      const end = backgroundEnd(item, toolResult(item));
      if (end) push({ event: "background_end", data: end });
      return;
    }
    const own = ownCall(start.tool, start.arguments, this.#chatId);
    push({
      event: "tool_end",
      data: {
        id: item.id,
        tool: own?.tool ?? start.tool,
        status,
        result: own ? jsonResult(toolResult(item)) : toolResult(item),
        ...(item.type === "file_change" ? { changes: fileChanges(item) } : {}),
        ...(item.type === "command_execution" && item.exitCode !== undefined ? { exit_code: item.exitCode } : {}),
        ...(item.type === "dynamic_tool" ? visualOf(item) : {}),
        ...parent,
      },
    });
  }

  #context(projection: T3Projection, out: TurnFrame[]): void {
    const { providerTurns, providerThreads } = projection;
    if (this.#usageOf?.[0] === providerTurns && this.#usageOf[1] === providerThreads) return;
    this.#usageOf = [providerTurns, providerThreads];
    const providerThread = providerThreads.find((thread) => thread.id === projection.thread.activeProviderThreadId) ?? null;
    const live = latestProviderTurnTokenUsage(keptProviderTurns(projection), projection, providerThread);
    const usage = deriveLatestContextWindowSnapshot(projection.visibleTurnItems, live, providerThread);
    if (!usage) return;
    const count = <K extends string>(name: K, value: number | null | undefined) => (value == null ? {} : ({ [name]: value } as Record<K, number>));
    const data = {
      used_tokens: usage.usedTokens,
      context_window: usage.maxTokens ?? null,
      ...count("auto_compact_threshold", usage.autoCompactThreshold),
      ...count("input_tokens", usage.inputTokens),
      ...count("cached_input_tokens", usage.cachedInputTokens),
      ...count("output_tokens", usage.outputTokens),
      ...count("reasoning_tokens", usage.reasoningOutputTokens),
    };
    const key = JSON.stringify(data);
    if (key === this.#usage) return;
    this.#usage = key;
    out.push({ turnId: latestStarted(projection), frame: { event: "context_usage", data } });
  }

  /** The tool call that a request is about, and the turn of both. */
  #origin(projection: T3Projection, requestId: string): { readonly tool: Sent | undefined; readonly turnId: string | null } {
    const request = projection.runtimeRequests.find((candidate) => candidate.id === requestId);
    const nativeId = request?.nativeRequestRef?.nativeId ?? "";
    const row = projection.turnItems.findLast((item) => (item.type === "approval_request" || item.type === "user_input_request") && item.requestId === requestId);
    const tool = [...this.#items.values()].findLast(({ item, tool, ended }) => {
      const native = item.nativeItemRef?.nativeId;
      return tool && !ended && ((native && isAbout(nativeId, native)) || item.nodeId === request?.nodeId);
    });
    if (!tool && row) return { tool: this.#skynetCall(row), turnId: row.runId };
    return { tool, turnId: row?.runId ?? tool?.item.runId ?? projection.nodes.find((node) => node.id === request?.nodeId)?.runId ?? null };
  }

  /**
   * OpenCode does not say which call it asks about, only the tool's name. That is enough for a Skynet tool while exactly
   * one call of it runs. With two of them the arguments are unknown, so the CLI's card stays.
   */
  #skynetCall(row: T3TurnItem): Sent | undefined {
    if (!row.title?.startsWith(`${serverName(this.#chatId)}_`)) return undefined;
    const calls = [...this.#items.values()].filter(({ item, ended }) => item.type === "dynamic_tool" && item.toolName === row.title && item.runId === row.runId && !ended);
    return calls.length === 1 && calls[0]!.started ? calls[0] : undefined;
  }

  #pending(projection: T3Projection, out: TurnFrame[]): void {
    const { approvals, userInputs } = derivePendingThreadRequests(projection);
    for (const approval of approvals) {
      if (this.#requests.has(approval.requestId)) continue;
      const { tool, turnId } = this.#origin(projection, approval.requestId);
      const call = tool?.tool;
      const name = call?.tool ?? approval.requestKind;
      this.#requests.set(approval.requestId, { kind: "approval", tool: name, turnId });
      out.push({
        turnId,
        frame: {
          event: "pending_approval",
          data: {
            id: approval.requestId,
            tool: name,
            arguments: call?.arguments ?? {},
            native: true,
            kind: call?.kind === "mcp_tool" ? "mcp_tool" : APPROVAL_KINDS[approval.requestKind],
            ...(tool?.item.parentItemId ? { parent_id: tool.item.parentItemId } : {}),
            ...(approval.detail ? { detail: approval.detail } : {}),
            ...(approval.reason ? { reason: approval.reason } : {}),
            options: offeredApprovalOptions(projection, approval),
          },
        },
      });
    }
    for (const input of userInputs) {
      if (this.#requests.has(input.requestId)) continue;
      const { turnId } = this.#origin(projection, input.requestId);
      this.#requests.set(input.requestId, { kind: "question", tool: "", turnId });
      out.push({
        turnId,
        frame: {
          event: "user_input_request",
          data: {
            request_id: input.requestId,
            questions: input.questions.map((question) => ({
              id: question.id,
              question: question.question,
              header: question.header,
              options: question.options.map((option) => ({ label: option.label, description: option.description })),
              multi_select: question.multiSelect,
              ...(question.maxSelections ? { max_selections: question.maxSelections } : {}),
              ...(question.required === false ? { optional: true } : {}),
            })),
          },
        },
      });
    }
    for (const [requestId, sent] of this.#requests) {
      const request = projection.runtimeRequests.find((candidate) => candidate.id === requestId);
      if (request?.status === "pending") continue;
      this.#requests.delete(requestId);
      const expired = request?.status !== "resolved" ? { expired: true } : {};
      const decision = request?.decision;
      out.push({
        turnId: sent.turnId,
        frame:
          sent.kind === "question"
            ? { event: "user_input_resolved", data: { request_id: requestId, ...expired } }
            : {
                event: "approval_resolved",
                data: {
                  id: requestId,
                  tool: sent.tool,
                  approved: decision === "accept" || decision === "acceptForSession" || decision === "acceptAlways",
                  scope: decision === "acceptForSession" ? "conversation" : decision === "acceptAlways" ? "always" : decision === "cancel" ? "cancel" : "once",
                  ...expired,
                },
              },
      });
    }
  }
}

/** The turn that a change of the whole chat goes with. */
const latestStarted = (projection: T3Projection) => projection.runs.findLast((run) => run.startedAt !== null)?.id ?? null;

/** T3 takes the id of the call for its request, in some CLIs with more text before it. */
const isAbout = (requestId: string, callId: string) => requestId === callId || requestId.endsWith(`:${callId}`) || requestId === `mcp_tool_call_approval_${callId}`;

const joined = (texts: ReadonlyMap<string, string>) => [...texts.values()].join("\n\n");

/** The smallest patch from the old text to the new text. `replace` counts UTF-16 units at the end. */
function textPatch(old: string, text: string): { readonly chunk: string; readonly replace?: number } {
  if (text.startsWith(old)) return { chunk: text.slice(old.length) };
  let common = 0;
  while (common < old.length && common < text.length && old.charCodeAt(common) === text.charCodeAt(common)) common++;
  // Do not cut an emoji in half.
  if (common > 0 && /[\uD800-\uDBFF]/.test(old[common - 1]!)) common--;
  return { chunk: text.slice(common), replace: old.length - common };
}

/** OpenCode names a call `server_tool`, and both parts can hold "_". Only Skynet's own server is known here. */
function dottedName(name: string, chatId: string): string {
  if (!name.startsWith("skynet-")) return name;
  const server = serverName(chatId);
  return name.startsWith(`${server}_`) ? `${server}.${name.slice(server.length + 1)}` : name;
}

/**
 * A call of the chat's own Skynet server, with the plain name that Skynet's cards know. The user can name a server
 * `skynet-x`, so the whole server name must match. An approval keeps the full name, because Skynet's gate checks it.
 */
function ownCall(name: string, args: ToolStart["arguments"], chatId: string): Pick<ToolStart, "tool" | "arguments"> | undefined {
  const server = serverName(chatId);
  const prefix = [`mcp__${server}__`, `${server}.`].find((start) => name.startsWith(start));
  if (!prefix) return undefined;
  const tool = name.slice(prefix.length);
  // A CLI without its own tool search runs most of Skynet's tools through this one.
  if (tool !== "call_tool" || typeof args.name !== "string") return { tool, arguments: args };
  return { tool: args.name, arguments: asRecord(args.arguments) };
}

/** Skynet's server gives an object as JSON text, and the cards read the object. */
function jsonResult(result: unknown): unknown {
  if (typeof result !== "string" || !/^\s*[{[]/.test(result)) return result;
  try {
    return JSON.parse(result);
  } catch {
    return result;
  }
}

/** Codex and ACP CLIs name an MCP call `server.tool`, Claude names it `mcp__server__tool`. */
const isMcpTool = (name: string) => name.startsWith("mcp__") || /^[\w-]+\.[\w-]+$/.test(name);

function toolStatus(status: T3TurnItem["status"]): ToolStatus | undefined {
  switch (status) {
    case "completed":
      return "ok";
    case "failed":
      return "error";
    case "cancelled":
    case "interrupted":
      return "stopped";
    case "idle":
    case "pending":
    case "running":
    case "waiting":
      return undefined;
    default:
      unknownKind("tool status", status);
      return undefined;
  }
}

/** The chat reads the page itself with `visuals.open`. */
function visualOf({ toolName, output }: { readonly toolName: string | null; readonly output?: unknown }): { visual?: "html" | "app" } {
  if (toolName === null) return {};
  if (htmlRenderFromToolItem({ toolName, output })) return { visual: "html" };
  return mcpAppFromToolItem({ toolName, output }) ? { visual: "app" } : {};
}

function toolResult(item: ToolItem): unknown {
  switch (item.type) {
    case "command_execution":
    case "dynamic_tool":
      return turnItemOutputText(item) ?? "";
    case "file_search":
    case "web_search":
      return item.results ?? [];
    case "subagent":
      return item.result ?? "";
    case "file_change":
      return null; // `changes` holds it.
  }
}

function fileChanges(item: Extract<T3TurnItem, { type: "file_change" }>): ReadonlyArray<FileChange> {
  if (!item.changes?.length) return [{ path: item.fileName, change: item.operation ?? "edit", diff: item.diffStr ?? "" }];
  return item.changes.map((change) => ({
    path: change.path,
    change: change.operation,
    diff: item.changes!.length === 1 ? (item.diffStr ?? "") : "",
    ...(change.oldPath ? { old_path: change.oldPath } : {}),
  }));
}

const asRecord = (value: unknown): Readonly<Record<string, unknown>> =>
  value !== null && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : { input: value };
