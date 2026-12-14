import type { GeneralistAgentHandlers, TurnErrorDetails } from "./stream";

/** True when `value` is the auto-review's `{denied: true}` block. */
function isDenial(value: unknown): value is { denied: true } {
  return typeof value === "object" && value !== null && (value as { denied?: unknown }).denied === true;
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
    case "reasoning_patch":
      handlers.onReasoningPatch?.(String(data.chunk ?? ""));
      break;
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
    case "tool_start":
      handlers.onToolStart?.({
        id: String(data.id ?? ""),
        tool: String(data.tool ?? ""),
        reason: String(data.reason ?? ""),
        arguments: (data.arguments as Record<string, unknown>) ?? {},
      });
      break;
    case "tool_end":
      handlers.onToolEnd?.({
        id: String(data.id ?? ""),
        tool: String(data.tool ?? ""),
        status: String(data.status ?? "ok"),
        result: data.result,
      });
      break;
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
        ...(data.chat_rule === true ? { chat_rule: true } : {}),
        ...(isDenial(data.auto_review)
          ? { auto_review: { denied: true as const } }
          : {}),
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
    case "message_patch":
      handlers.onMessagePatch?.(String(data.chunk ?? ""));
      break;
    case "message_reset":
      handlers.onMessageReset?.();
      break;
    case "media_notice": {
      const ids = Array.isArray(data.reference_ids) ? data.reference_ids.map(String) : [];
      if (ids.length) handlers.onMediaNotice?.(ids);
      break;
    }
    case "steer_applied":
      handlers.onSteerApplied?.({
        ids: Array.isArray(data.ids) ? data.ids.map(String) : [],
        text: String(data.text ?? ""),
        ...(typeof data.message_id === "number" ? { message_id: data.message_id } : {}),
      });
      break;
    case "conversation_meta":
      handlers.onConversationMeta?.({
        conversation_id: String(data.conversation_id ?? ""),
        title: String(data.title ?? ""),
        ...(typeof data.user_message_id === "number" ? { user_message_id: data.user_message_id } : {}),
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
      handlers.onCompaction?.(data);
      break;
    case "compaction_error":
      handlers.onCompactionError?.({
        cents: typeof data.cents === "number" && Number.isFinite(data.cents) ? data.cents : null,
      });
      break;
    case "turn_stats":
      if (data.stats) handlers.onTurnStats?.(data.stats);
      break;
    case "error": {
      const message = String(data.error ?? unknownError());
      const code = typeof data.code === "string" ? data.code : undefined;
      const details = errorDetails(data);
      if (details) handlers.onError(message, code, details);
      else handlers.onError(message, code);
      break;
    }
  }
}

/** The usage-limit fields of an `error` event; undefined when it has none. */
export function errorDetails(data: Record<string, unknown>): TurnErrorDetails | undefined {
  const text = (value: unknown) => (typeof value === "string" && value ? value : undefined);
  const details: TurnErrorDetails = {
    provider: text(data.provider),
    resetAt: text(data.reset_at),
    model: text(data.model),
    // Only a web page: the card opens it in a new tab or the system browser.
    buyUrl: text(data.buy_url)?.startsWith("https://") ? text(data.buy_url) : undefined,
  };
  return details.provider || details.resetAt || details.model ? details : undefined;
}
