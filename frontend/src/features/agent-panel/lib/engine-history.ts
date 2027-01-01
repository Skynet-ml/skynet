/** Turns the saved turns of a local engine chat into rows of the same shape as the server's saved messages. */
import type { ChatMessage, ChatSnapshot } from "@/features/local-engine/types";
import { ownText } from "@/features/local-engine/turns";
import { appendNarration, type NarrationPart } from "@/shared/lib/narration";
import type { AgentRequest } from "@/shared/ui/agent/types";

import type { StoredMedia } from "./chat-media";
import { withRequest } from "./stream-events";
import { addTranscriptChunk, transcriptOf } from "./subagent-calls";

interface EngineCall extends Record<string, unknown> {
  id: string;
  status: "done" | "error";
  payload: Record<string, unknown>;
}

/** The part of a saved message that the engine fills. */
export interface EngineRow {
  role: "user" | "assistant";
  content: string;
  created_at: string;
  tool_calls?: EngineCall[];
  model?: string | null;
  stats?: Record<string, unknown> | null;
  plan?: string | null;
  proposed_plan?: boolean;
  thinking?: Array<Record<string, unknown>>;
  notices?: Array<Record<string, unknown>>;
  commentary?: string;
  narration?: NarrationPart[];
  todos?: unknown;
  requests?: AgentRequest[];
  steer?: boolean;
  media?: StoredMedia[];
}

const grow = (text: string, chunk: string, replace = 0) =>
  (replace > 0 ? text.slice(0, Math.max(0, text.length - replace)) : text) + chunk;

/** Rebuilds one answer from its frames, as the live chat builds it from the stream. */
function answerRow(message: ChatMessage): EngineRow {
  const at = new Date(message.createdAt).getTime();
  const calls: EngineCall[] = [];
  const thinking: Array<{ reasoning: string; startedAt: null; endedAt: number; toolsBefore: number }> = [];
  const notices: Array<Record<string, unknown>> = [];
  // Text or a call ends a stretch of thinking.
  let thinks = false;
  let content = "";
  let commentary = "";
  let narration: NarrationPart[] = [];
  const row: EngineRow = { role: "assistant", content: "", created_at: message.createdAt };

  const addToSubagent = (parentId: string, kind: "text" | "thinking", chunk: string, replace = 0) => {
    const parent = calls.find((call) => call.id === parentId);
    if (!parent) return;
    const own = calls.filter((call) => call.payload.parentId === parentId).length;
    parent.payload.transcript = addTranscriptChunk(transcriptOf(parent.payload), kind, chunk, replace, own, at);
  };

  for (const { event, data } of message.frames) {
    switch (event) {
      case "message_patch":
        if (data.parent_id) {
          addToSubagent(data.parent_id, "text", data.chunk, data.replace);
          break;
        }
        thinks = false;
        if (data.phase === "commentary") {
          commentary = grow(commentary, data.chunk, data.replace);
          narration = appendNarration(narration, data.chunk, calls.length, data.replace);
        } else content = grow(content, data.chunk, data.replace);
        break;
      case "reasoning_patch": {
        if (data.parent_id) {
          addToSubagent(data.parent_id, "thinking", data.chunk, data.replace);
          break;
        }
        const last = thinking.at(-1);
        if (thinks && last) last.reasoning = grow(last.reasoning, data.chunk, data.replace);
        else thinking.push({ reasoning: data.chunk, startedAt: null, endedAt: at, toolsBefore: calls.length });
        thinks = true;
        break;
      }
      case "tool_start":
        thinks = false;
        calls.push({
          id: data.id,
          tool: data.tool,
          reason: data.reason,
          // A call without an end belongs to a turn that stopped.
          status: "done",
          startedAt: at,
          endedAt: at,
          payload: {
            arguments: data.arguments,
            ...(data.kind ? { kind: data.kind } : {}),
            ...(data.parent_id ? { parentId: data.parent_id } : {}),
          },
        });
        break;
      case "tool_end": {
        const call = calls.find((each) => each.id === data.id);
        if (!call) break;
        call.status = data.status === "error" ? "error" : "done";
        Object.assign(call.payload, {
          ...(data.changes ? { changes: data.changes } : {}),
          ...(data.exit_code !== undefined ? { exitCode: data.exit_code } : {}),
          ...(data.status === "stopped" ? { stopped: true } : {}),
          ...(data.background ? { background: true, stoppable: data.stoppable !== false } : {}),
          ...(data.visual ? { visual: data.visual } : {}),
          result: data.result,
        });
        break;
      }
      case "background_end": {
        const call = calls.find((each) => each.id === data.id);
        if (!call) break;
        const { id: _id, backgroundReport: report, ...end } = data;
        Object.assign(call.payload, end);
        // The subagent's own text can hold its report already.
        if (report && transcriptOf(call.payload).at(-1)?.text.trim() !== report) addToSubagent(data.id, "text", report);
        break;
      }
      case "plan":
        row.plan = data.text;
        break;
      case "todo_update":
        row.todos = { explanation: data.explanation, steps: data.steps };
        break;
      case "compaction":
        notices.push({ level: "info", kind: "compaction", message: "", at });
        break;
      case "agent_request":
        row.requests = withRequest(row.requests, data);
        break;
      case "provider_notice":
        notices.push({ ...data, at });
        break;
      case "error":
        if (data.error) notices.push({ level: "error", kind: data.code ?? "error", message: data.error, at });
        break;
      case "done":
        row.model = data.model ?? null;
        row.stats = { ...data.stats };
        // The final text wins only when no text came before it.
        content ||= data.assistant_message ?? "";
        break;
      default:
    }
  }
  return {
    ...row,
    content,
    ...(calls.length ? { tool_calls: calls } : {}),
    ...(thinking.length ? { thinking } : {}),
    ...(notices.length ? { notices } : {}),
    ...(commentary ? { commentary, narration } : {}),
  };
}

/**
 * The saved rows of an engine chat. The answer of the running turn is not in them, because the live
 * stream draws it, as for every other chat. `media` has the files of the user's messages, by message id.
 */
export function engineRows(
  snapshot: Pick<ChatSnapshot, "messages" | "activeTurnId"> & { chat: Pick<ChatSnapshot["chat"], "interactionMode"> },
  media?: ReadonlyMap<string, StoredMedia[]>,
): EngineRow[] {
  const rows: EngineRow[] = [];
  const started = new Set<string>();
  for (const message of snapshot.messages) {
    if (message.role === "user") {
      // The engine writes the answer of a form as a message, and the form's card shows it already.
      if (message.id.startsWith("async-answer:")) continue;
      const joined = message.turnId !== null && started.has(message.turnId);
      if (message.turnId) started.add(message.turnId);
      const files = media?.get(message.id);
      rows.push({
        role: "user",
        content: ownText(message.text),
        created_at: message.createdAt,
        ...(joined ? { steer: true } : {}),
        ...(files ? { media: files } : {}),
      });
    } else if (message.turnId === null || message.turnId !== snapshot.activeTurnId) {
      const row = answerRow(message);
      rows.push(message.frames.length ? row : { ...row, content: message.text });
    }
  }
  const last = rows.at(-1);
  // Only the last plan can still wait for the user's go.
  if (last?.plan && snapshot.chat.interactionMode === "plan") last.proposed_plan = true;
  return rows;
}
