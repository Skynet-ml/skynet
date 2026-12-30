/**
 * The frames of Skynet's contracts/chat-stream/schema.json that the adapter emits.
 * Field names and optionality follow the schema; every object there refuses extra fields.
 */
export type ToolStatus = "ok" | "error" | "stopped";
export type ApprovalOption = "accept" | "accept_for_session" | "accept_always" | "decline" | "cancel";

export interface FileChange {
  readonly path: string;
  readonly change: string;
  readonly diff: string;
  readonly old_path?: string;
}

export interface StreamQuestion {
  readonly id: string;
  readonly question: string;
  readonly header?: string;
  readonly options?: ReadonlyArray<{ readonly label: string; readonly description?: string }>;
  readonly multi_select?: boolean;
  readonly max_selections?: number;
  readonly optional?: boolean;
}

export interface TurnStats {
  readonly input_tokens: number | null;
  readonly cached_input_tokens?: number;
  readonly output_tokens: number | null;
  readonly reasoning_tokens?: number;
  readonly cents: number | null;
  readonly duration_ms: number;
}

export interface ChatStreamEvents {
  readonly message_patch: { readonly chunk: string; readonly phase?: "commentary" | "final"; readonly parent_id?: string; readonly replace?: number };
  readonly reasoning_patch: { readonly chunk: string; readonly parent_id?: string; readonly replace?: number };
  readonly plan: { readonly text: string };
  readonly todo_update: {
    readonly explanation: string;
    readonly steps: ReadonlyArray<{ readonly step: string; readonly status: "pending" | "in_progress" | "completed" }>;
    readonly status: string;
  };
  readonly tool_start: {
    readonly id: string;
    readonly tool: string;
    readonly reason: string;
    readonly arguments: Readonly<Record<string, unknown>>;
    readonly kind?: string;
    readonly parent_id?: string;
    readonly native?: boolean;
  };
  /** `skipped`: text before `chunk` is lost. */
  readonly tool_output: { readonly id: string; readonly chunk: string; readonly skipped?: true };
  readonly tool_end: {
    readonly id: string;
    readonly tool: string;
    readonly status: ToolStatus;
    readonly result: unknown;
    readonly parent_id?: string;
    readonly changes?: readonly FileChange[];
    readonly exit_code?: number;
    /** The call goes on after its turn. `background_end` brings its end. */
    readonly background?: boolean;
    readonly stoppable?: boolean;
  };
  readonly background_end: {
    readonly id: string;
    readonly backgroundEnd: "completed" | "cancelled" | "failed" | "lost";
    readonly backgroundEndedAt?: number;
    readonly backgroundExitCode?: number;
    readonly backgroundOutput?: string;
    readonly backgroundReport?: string;
  };
  /** An empty objective removes the goal. */
  readonly goal_update: { readonly objective: string; readonly status: string };
  readonly pending_approval: {
    readonly id: string;
    readonly tool: string;
    readonly arguments: Readonly<Record<string, unknown>>;
    readonly native?: boolean;
    readonly kind?: string;
    readonly title?: string;
    readonly detail?: string;
    readonly reason?: string;
    readonly parent_id?: string;
    readonly options?: readonly ApprovalOption[];
  };
  readonly approval_resolved: {
    readonly id: string;
    readonly tool: string;
    readonly approved: boolean;
    readonly scope: "once" | "conversation" | "always" | "cancel";
    readonly note?: string;
    readonly expired?: boolean;
  };
  readonly user_input_request: { readonly request_id: string; readonly questions: readonly StreamQuestion[] };
  readonly user_input_resolved: { readonly request_id: string; readonly expired?: boolean };
  readonly steer_applied: { readonly ids: readonly string[]; readonly text: string };
  readonly context_usage: {
    readonly used_tokens: number | null;
    readonly context_window: number | null;
    readonly auto_compact_threshold?: number;
    readonly input_tokens?: number;
    readonly cached_input_tokens?: number;
    readonly output_tokens?: number;
    readonly reasoning_tokens?: number;
  };
  readonly compaction_start: { readonly reason: string; readonly source?: string };
  readonly compaction: { readonly summary: string; readonly source?: "cli"; readonly tokens_before?: number; readonly tokens_after?: number };
  readonly provider_notice: { readonly level: "info" | "warning" | "error"; readonly kind: string; readonly message: string };
  readonly prompt_suggestions: { readonly suggestions: readonly string[] };
  readonly conversation_title: { readonly conversation_id: string; readonly title: string; readonly cut_title: string };
  readonly done: { readonly assistant_message?: string; readonly model?: string; readonly stats: TurnStats };
  readonly error: { readonly error?: string; readonly code?: string };
  readonly turn_end: Readonly<Record<string, never>>;
}

export type ChatStreamFrame = {
  readonly [E in keyof ChatStreamEvents]: { readonly event: E; readonly data: ChatStreamEvents[E] };
}[keyof ChatStreamEvents];
