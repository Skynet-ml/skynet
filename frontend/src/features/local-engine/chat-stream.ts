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
    readonly steps: ReadonlyArray<{ readonly step: string; readonly status: "pending" | "in_progress" | "completed"; readonly duration_ms?: number }>;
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
    /** The CLI's own id of a call of a Skynet tool. The events of the tool itself have it too, when the CLI sends it. */
    readonly native_id?: string;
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
    /** The call drew a page or an app. `visuals.open` reads it. */
    readonly visual?: "html" | "app";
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
  readonly provider_notice: {
    readonly level: "info" | "warning" | "error";
    readonly kind: string;
    readonly message: string;
    /** The MCP server that the chat can sign in to. `requested`: the agent added it for the user. */
    readonly mcp_sign_in?: { readonly chat_id: string; readonly provider_thread_id: string; readonly server: string; readonly requested: boolean };
    /** Background work of the turns above woke the agent, so this turn continues their block. */
    readonly wake?: true;
  };
  /** Only the engine sends it. The same id again is the new state of the request. It never holds a secret or a pairing code. */
  readonly agent_request: {
    readonly id: string;
    /** The chat that answers. In a chat that was split off, `answerable` is false. */
    readonly chat_id: string;
    readonly kind: "secret" | "link" | "handoff" | "feedback" | "chat";
    readonly status: "pending" | "saved" | "declined" | "cancelled" | "linked" | "failed" | "accepted" | "sent" | "created";
    readonly answerable: boolean;
    /** What the secret is, or the computer that the agent means. */
    readonly label?: string;
    readonly reason?: string;
    /** The page with the secret, or the address of the computer. */
    readonly url?: string;
    readonly placeholder?: string;
    /** `file`: the agent reads the secret from a private file. Absent: it gets only a reference. */
    readonly delivery?: "file";
    readonly fields?: ReadonlyArray<{
      readonly name: string;
      readonly label: string;
      readonly placeholder?: string;
      readonly secret?: boolean;
      readonly optional?: boolean;
    }>;
    readonly environment_id?: string;
    readonly project_id?: string;
    /** The access that the agent asks for, then the access that the link has. */
    readonly access?: string;
    /** Words of the user that name the computer, for example "vps". */
    readonly hint?: string;
    /** The computer of the answer. */
    readonly name?: string;
    /** The chat that the agent started. */
    readonly target_chat_id?: string;
    /** A problem that the user asked the agent to report. T3 already took names, paths and secrets that it knows out of the texts. */
    readonly report?: {
      readonly kind: "bug" | "confusing" | "missing_capability" | "wrong_docs" | "other";
      readonly subject: string;
      readonly expected: string;
      readonly actual: string;
      readonly workaround: string;
      /** The steps of the chat without a message text. */
      readonly outline?: ReportSteps;
      /** The same steps with the messages. The user adds them, or not. */
      readonly conversation?: ReportSteps;
    };
  };
  readonly prompt_suggestions: { readonly suggestions: readonly string[] };
  readonly conversation_title: { readonly conversation_id: string; readonly title: string; readonly cut_title: string };
  readonly done: { readonly assistant_message?: string; readonly model?: string; readonly stats: TurnStats };
  readonly error: { readonly error?: string; readonly code?: string };
  readonly turn_end: Readonly<Record<string, never>>;
}

export interface ReportSteps {
  /** T3 left steps out or cut a text. */
  readonly truncated: boolean;
  readonly steps: ReadonlyArray<{
    readonly turn: number;
    readonly type: "user" | "assistant" | "tool";
    readonly tool?: string;
    readonly outcome?: "ok" | "error" | "unfinished";
    readonly duration_ms?: number;
    readonly length?: number;
    readonly text?: string;
  }>;
}

export type ChatStreamFrame = {
  readonly [E in keyof ChatStreamEvents]: { readonly event: E; readonly data: ChatStreamEvents[E] };
}[keyof ChatStreamEvents];
