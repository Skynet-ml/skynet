/** The public interface of the adapter. It has no T3 types, so a T3 update cannot change it. */
import type { ChatStreamEvents, ChatStreamFrame } from "./chat-stream.ts";

export type Unsubscribe = () => void;
/** `closed` is final: `close()` was called, or another client signed in to the same server. */
export type ConnectionState = "connecting" | "connected" | "closed";

export type LocalChatErrorCode =
  | "disconnected" // Not sent, or the answer was lost. Read the state before a new try.
  | "refused" // T3 answered with an error.
  | "invalid" // The caller passed something the adapter does not accept.
  | "not_found"
  | "unsupported" // T3 or this provider cannot do it.
  | "not_implemented";

export class LocalChatError extends Error {
  readonly code: LocalChatErrorCode;
  readonly t3Tag: string | undefined;
  /** Machine-readable. The method that throws it lists the values. */
  readonly reason: string | undefined;
  constructor(code: LocalChatErrorCode, message: string, options: { cause?: unknown; t3Tag?: string; reason?: string } = {}) {
    super(message, { cause: options.cause });
    this.name = "LocalChatError";
    this.code = code;
    this.t3Tag = options.t3Tag;
    this.reason = options.reason;
  }
}

/**
 * approval-required: asks before commands and edits. auto-accept-edits: asks before commands.
 * auto: the provider's own safety check decides. full-access: never asks.
 */
export type PermissionMode = "approval-required" | "auto-accept-edits" | "auto" | "full-access";
export type InteractionMode = "default" | "plan";

export interface ModelChoice {
  /** One provider account, for example `codex` or `claude_work`. */
  readonly account: string;
  readonly model: string;
  /** Option id to value, for example `{ effort: "high" }`. Ids come from `models.list()`. */
  readonly options?: Readonly<Record<string, string | boolean>>;
}

export type Workspace =
  | { readonly type: "folder" }
  | { readonly type: "new-worktree"; readonly baseRef: string; readonly branch?: string; readonly fromOrigin?: boolean; /** The project's repositories that get a worktree too. Without it, all up to eight. */ readonly repositories?: readonly string[] }
  | { readonly type: "existing-worktree"; readonly path: string; readonly branch?: string };

export type ChatStatus = "idle" | "starting" | "running" | "waiting" | "queued" | "failed";

export interface ChatPull {
  readonly number: number;
  readonly title: string | null;
  readonly state: "open" | "draft" | "closed" | "merged";
  readonly others: number;
  readonly layers: number | null;
}

export interface ChatIssue {
  readonly key: string;
  readonly title: string;
}

export interface ChatSummary {
  readonly id: string;
  readonly folder: string;
  /** Only with `true`: the chat has no project, and `folder` is the engine's own place for such chats. */
  readonly noProject?: true;
  readonly title: string;
  readonly status: ChatStatus;
  readonly model: ModelChoice;
  readonly permissionMode: PermissionMode;
  readonly interactionMode: InteractionMode;
  readonly branch: string | null;
  readonly worktreePath: string | null;
  /** The pull request of the chat, as its list row shows it. `layers` is for a stack, `others` counts more linked ones. */
  readonly pull: ChatPull | null;
  /** Only when the chat's branch has a pull request and the chat has no current link: the address of that pull request. */
  readonly branchPull?: string;
  /** Only when the chat has linked issues, each as its tracker named it at the time of the link. */
  readonly issues?: readonly ChatIssue[];
  /** Only when a program runs in a terminal of the chat: the number of such terminals. */
  readonly runningTerminals?: number;
  /** Only when subagents of the chat run now: how many. */
  readonly runningSubagents?: number;
  /** Only when the chat ran on other accounts before: the last two at most, the oldest first. */
  readonly earlierAccounts?: readonly string[];
  readonly archived: boolean;
  readonly pinned: boolean;
  readonly done: boolean;
  /** False: the engine never marks this chat as done by itself. */
  readonly autoDone: boolean;
  /** The ISO time when a snoozed chat comes back. Null when it is not snoozed, and when it needs the user before that time. */
  readonly wakesAt: string | null;
  readonly group: string | null;
  readonly tags: readonly string[];
  readonly needsAnswer: boolean;
  /** Whether the chat has a result that the user did not read. Null while the engine has no read mark from Skynet. */
  readonly unread: boolean | null;
  /** The place in the order that the user made by hand: a smaller key is higher. Pinned chats have their own order. Null for a chat that is done or archived. */
  readonly orderKey: string | null;
  readonly lastError: string | null;
  readonly parentId: string | null;
  /** A side chat lives beside its parent chat, so it is not a row in a chat list. */
  readonly sideChat: boolean;
  /** False until the first message of its own. */
  readonly started: boolean;
  readonly createdAt: string;
  readonly updatedAt: string;
}

/** A Streamable HTTP MCP server for one chat only. Keep the URL and token the same for the chat's whole life. */
export interface ChatToolServer {
  readonly url: string;
  readonly token: string;
}

export interface CreateChatInput {
  /** Choose it before the call. The same id twice is refused, so a repeated create is safe. */
  readonly id: string;
  readonly folder: string;
  readonly title: string;
  readonly model: ModelChoice;
  /** Required. T3's own default is full-access, so the adapter never leaves it out. */
  readonly permissionMode: PermissionMode;
  readonly interactionMode?: InteractionMode;
  readonly workspace?: Workspace;
  readonly toolServer?: ChatToolServer;
  /**
   * Continues an existing session of the CLI, in the folder of that session. The old messages do not show.
   * T3 cannot check a Claude or Codex session here: when it is gone, the first turn fails.
   */
  readonly resume?: { readonly sessionId: string };
}

/** One element of a captured window. `bounds` are pixels of the picture; without them the place is not known. */
export type SnapShotElement = {
  readonly role: string;
  readonly name?: string;
  readonly value?: string;
  readonly description?: string;
  readonly bounds?: { readonly x: number; readonly y: number; readonly width: number; readonly height: number };
  readonly children: readonly SnapShotElement[];
};

/** The window that a screenshot shows. */
export type SnapShotSource = {
  readonly app: string;
  readonly title: string;
  /** ISO time. */
  readonly capturedAt: string;
  /** The text that the window had on screen. */
  readonly text?: { readonly text: string; readonly truncated: boolean };
  /** The elements that the window had on screen. The agent gets them in place of the text. */
  readonly tree?: { readonly imageSize: { readonly width: number; readonly height: number }; readonly truncated: boolean; readonly root: SnapShotElement };
};

export type Attachment = {
  readonly name: string;
  readonly mimeType: string;
  readonly data: Uint8Array;
  readonly source?: SnapShotSource;
};

export interface SendInput {
  /** Idempotency key and T3 message id. Unique over all chats: T3 stores it as one global key. */
  readonly messageId: string;
  readonly text: string;
  readonly attachments?: readonly Attachment[];
  /** `queue` waits for the running turn. `steer` joins it. `restart` stops it and starts again. */
  readonly delivery?: "queue" | "steer" | "restart";
  /** Default true: a send moves the chat to a free account of the same CLI when its account is at its limit. */
  readonly switchAccountAtLimit?: boolean;
}

export interface ApprovalAnswer {
  readonly requestId: string;
  readonly decision: "accept" | "accept_for_session" | "accept_always" | "decline" | "cancel";
  /** Tells the agent why. Only some providers read it. */
  readonly feedback?: string;
}

export interface QuestionAnswer {
  readonly requestId: string;
  /** Question id to the chosen label, the typed text, or several labels. */
  readonly answers: Readonly<Record<string, string | readonly string[]>>;
  /** Question id to its files. T3 names them in the answer to that question, for every CLI. */
  readonly attachments?: Readonly<Record<string, readonly Attachment[]>>;
  /** Question id to its files that `movedChat.addFile` stored before. T3 takes 100 files in the whole answer. */
  readonly uploads?: Readonly<Record<string, readonly LinkedFile[]>>;
}

/** The whole visible chat, built from T3's stored state. The UI can draw it without any past event. */
export interface ChatSnapshot {
  readonly chat: ChatSummary;
  /** The CLI's own id of the session, which its resume command takes. `null` before the first turn. */
  readonly nativeSessionId: string | null;
  readonly messages: readonly ChatMessage[];
  readonly activeTurnId: string | null;
  readonly queued: ReadonlyArray<{
    readonly turnId: string;
    readonly text: string;
    readonly held: boolean;
    readonly files?: ReadonlyArray<{ readonly id: string; readonly name: string; readonly mimeType: string }>;
  }>;
  readonly checkpoints: readonly ChatCheckpoint[];
  readonly hasEarlier: boolean;
  /** What T3 says for the chat's CLI session: true when `steer` joins the running turn. `null` before the first session. */
  readonly steer: boolean | null;
  /** Whether a message that joins the running turn can have files. `null` before the first session. */
  readonly steerFiles: boolean | null;
  /** The goal that the CLI works on. */
  readonly goal: { readonly objective: string; readonly status: string } | null;
}

export interface ChatMessage {
  readonly id: string;
  readonly turnId: string | null;
  readonly role: "user" | "assistant" | "system";
  readonly createdAt: string;
  /** For the assistant: the frames that rebuild this turn, in order. For the user: empty. */
  readonly frames: readonly ChatStreamFrame[];
  readonly text: string;
}

export interface ChatCheckpoint {
  readonly id: string;
  readonly scopeId: string;
  readonly turnId: string | null;
  readonly turnNumber: number;
  readonly ready: boolean;
  readonly files: ReadonlyArray<{ readonly path: string; readonly kind: string; readonly additions: number; readonly deletions: number }>;
}

export type ChatUpdate =
  /** Replace everything drawn so far. Sent first, and again after a reconnect that could not resume. */
  | { readonly type: "snapshot"; readonly snapshot: ChatSnapshot }
  /** One change of the turn, already in Skynet's chat-stream form. */
  | { readonly type: "frame"; readonly turnId: string | null; readonly sequence: number; readonly frame: ChatStreamFrame }
  /** The chat's own fields changed (title, mode, status, queue, checkpoints). */
  | { readonly type: "chat"; readonly snapshot: Omit<ChatSnapshot, "messages"> }
  | { readonly type: "connection"; readonly state: ConnectionState }
  | { readonly type: "error"; readonly error: LocalChatError };

/** How another chat belongs to this one. `delegated`: an agent with its own chat. `subagent`: one that the CLI runs itself. */
export type FamilyRelation = "parent" | "fork" | "delegated" | "subagent" | "transfer";

export type FamilyStatus = "idle" | "queued" | "running" | "waiting" | "completed" | "failed" | "stopped";

export interface FamilyMember {
  readonly chatId: string;
  readonly relation: FamilyRelation;
  readonly title: string | null;
  readonly sideChat: boolean;
  readonly status: FamilyStatus;
  readonly model: string | null;
  readonly createdAt: string | null;
  /** Only for an agent that this chat started. */
  readonly startedAt: string | null;
  readonly completedAt: string | null;
  /** The id for `turns.stopSubagent`. */
  readonly subagentId: string | null;
  /** The tool call in this chat that shows the agent. */
  readonly cardId: string | null;
  readonly canStop: boolean;
  /** When the end of a delegated task starts a turn here: each time, or only after the whole task settles. */
  readonly wakesParent: "always" | "settled_only" | null;
  readonly archived: boolean;
  /** False: the chat is gone, so it cannot open. */
  readonly exists: boolean;
}

export interface ChatFamily {
  /** The chat that `mergeBack` gives the result to. Null: this chat is not a fork. */
  readonly mergeBackInto: string | null;
  /** The parent first, then the newest first. */
  readonly members: readonly FamilyMember[];
}

/** One subagent that a provider ran by itself, with what its own log says. */
export interface NativeChild {
  readonly conversationId: string;
  readonly role: string;
  readonly prompt: string;
  /** The log has steps before the first one here. */
  readonly truncated: boolean;
  /** Null: the provider wrote no log yet. */
  readonly steps: readonly NativeStep[] | null;
}

export interface NativeStep {
  readonly index: number;
  readonly type: string;
  readonly status: string | null;
  readonly text: string | null;
  readonly toolCalls: ReadonlyArray<{ readonly name: string; readonly input: string }>;
}

export interface ThreadsApi {
  list(): Promise<readonly ChatSummary[]>;
  /** True when T3 does not have the chat. False while nobody knows, because the archived chats are still missing. */
  isGone(chatId: string): Promise<boolean>;
  /** Calls back with the full list now and after each change. */
  watch(onChange: (chats: readonly ChatSummary[]) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  create(input: CreateChatInput): Promise<ChatSummary>;
  get(chatId: string): Promise<ChatSnapshot>;
  /** Adds at least one older message, unless the chat has no more. */
  loadEarlier(chatId: string): Promise<ChatSnapshot>;
  /** The ids of the messages and tool calls of a chat that hold `query`, also inside the pages that the agent drew. */
  find(chatId: string, query: string): Promise<readonly string[]>;
  rename(chatId: string, title: string): Promise<void>;
  /** Lets a CLI write the title again, and gives the title that the chat then has. */
  regenerateTitle(chatId: string): Promise<string>;
  setArchived(chatId: string, archived: boolean): Promise<void>;
  setPinned(chatId: string, pinned: boolean): Promise<void>;
  /** The user read the chat, now or at the ISO time `at`. A later read mark stays. */
  markRead(chatId: string, at?: string): Promise<void>;
  /** Shows the last result of the chat as not read. T3 refuses it for a chat that has no finished turn. */
  markUnread(chatId: string): Promise<void>;
  delete(chatId: string): Promise<void>;
  fork(input: {
    readonly chatId: string;
    readonly newChatId: string;
    readonly afterTurnId?: string;
    readonly title?: string;
    /** Where the fork works. Without it the fork shares the folder or worktree of the source, as in T3. */
    readonly workspace?: Workspace;
    /** Required when the source chat has one: a T3 fork copies the source's tool switch. */
    readonly toolServer?: ChatToolServer;
    /** A side chat: it works beside the source, also during the source's turn, and goes away with it. */
    readonly sideChat?: boolean;
  }): Promise<ChatSummary>;
  /** Gives what a side chat or a fork found to its source. The source's CLI gets it with the source's next message. */
  mergeBack(chatId: string): Promise<void>;
  /** Deletes a side chat that got no message. One with a message stays, also when the message comes at the same time. */
  dropUnused(chatId: string): Promise<void>;
  search(query: string): Promise<ReadonlyArray<{ readonly chatId: string; readonly snippet: string }>>;
  /** The title and project folder of chats that a message links to, also when the list lacks them. A deleted or unknown chat is left out. */
  linkTitles(chatIds: readonly string[]): Promise<ReadonlyArray<{ readonly chatId: string; readonly title: string; readonly folder: string }>>;
  /** The parent, the forks and side chats, and the agents of a chat. */
  family(chatId: string): Promise<ChatFamily>;
  /** The subagents behind the chat of a subagent. Empty when the provider keeps no log of them. */
  nativeWork(chatId: string): Promise<readonly NativeChild[]>;
  /** Moves a chat to the project of `folder`, from its next turn on. Files do not move. Gives the new folder of the chat. */
  moveToProject(chatId: string, folder: string): Promise<string>;
  /** The chat stays in its project and works in `folder` from its next turn on. Files do not move. Gives the real path. */
  moveToFolder(chatId: string, folder: string): Promise<string>;
  /** Takes the chat out of its project and gives it a new empty folder of its own. Gives that folder. */
  leaveProject(chatId: string): Promise<string>;
}

export interface StreamApi {
  /** The first snapshot holds the newest turns. Call the result to stop. */
  open(chatId: string, onUpdate: (update: ChatUpdate) => void): OpenChat;
}

export interface OpenChat {
  (): void;
  /** Adds one page of older turns and sends a new snapshot. It does nothing when `hasEarlier` is false. */
  loadEarlier(): Promise<void>;
}

export interface TurnsApi {
  send(chatId: string, input: SendInput): Promise<void>;
  /** Stops the turn and holds the queue. */
  stop(chatId: string): Promise<void>;
  stopSubagent(chatId: string, subagentId: string): Promise<void>;
  /** Runs the held queue. With `turnId`, that waiting message starts now, in a chat where no turn runs. */
  resumeQueue(chatId: string, turnId?: string): Promise<void>;
  cancelQueued(chatId: string, turnId: string): Promise<void>;
  editQueued(chatId: string, turnId: string, text: string): Promise<void>;
  /** A waiting message joins the running turn now, as `steer` does. */
  promoteQueued(chatId: string, turnId: string): Promise<void>;
  /** Puts a waiting message before another one, or at the end. */
  reorderQueued(chatId: string, turnId: string, beforeTurnId?: string | null): Promise<void>;
  setModel(chatId: string, model: ModelChoice): Promise<void>;
  /**
   * Side chats get the mode too, but not with `onlyThisChat`. With `expected`, the mode that the caller saw, a stricter
   * mode that another client set after that comes back. The answer is then the newest mode that another client set,
   * also a looser one, or null. A `disconnected` error then has the reason `not_sent` when nothing changed. Without it
   * nobody knows the mode. Skynet's backend uses `expected`; the browser has no such argument.
   */
  setPermissionMode(chatId: string, mode: PermissionMode, onlyThisChat?: boolean, expected?: PermissionMode): Promise<PermissionMode | null>;
  setInteractionMode(chatId: string, mode: InteractionMode): Promise<void>;
  /** Null when no Stop waits. */
  stopState(chatId: string): Promise<StopState | null>;
  /** Kills the processes of the turn that ignored Stop. `turnId` keeps a late press from a newer turn. */
  forceStop(chatId: string, turnId?: string): Promise<ForceStopResult>;
  /** What the chat can do after a turn that did not finish. */
  recovery(chatId: string): Promise<TurnRecovery>;
  /** Continues the turn that stopped, met a usage limit or had no folder, then runs the held queue. Without such a turn it only runs the queue. */
  resume(chatId: string): Promise<void>;
  /** Makes the worktree of this turn again, then starts the turn. */
  retrySetup(chatId: string, turnId: string): Promise<void>;
  /** Ends the chat's CLI session. The next message starts one that continues the conversation. */
  disconnect(chatId: string): Promise<void>;
  /** As `disconnect`, and reads the CLI's skills, plugins and MCP servers again. */
  restartSession(chatId: string): Promise<void>;
}

export interface TurnRecovery {
  /** `resume` continues a turn now. */
  readonly resumable: boolean;
  /** The newest turn whose worktree could not be made, for `retrySetup`. */
  readonly retryTurnId: string | null;
  /** Messages wait until the user starts the queue again. `resume` starts it too. */
  readonly queueHeld: boolean;
  /** The chat has a CLI session that `disconnect` can end. */
  readonly connected: boolean;
}

/** A Stop that the CLI did not finish yet. `unresponsive`: it did not confirm in time, so Force stop is offered. */
export interface StopState {
  readonly state: "stopping" | "unresponsive";
  readonly turnId: string;
  readonly requestedAt: string;
}

/** What Force stop did. `shared`: other working chats use the same process, so it still runs. */
export interface ForceStopResult {
  readonly outcome: "killed" | "released" | "releasing" | "shared";
  readonly sharedWith: number;
}

export interface ApprovalsApi {
  answerApproval(chatId: string, answer: ApprovalAnswer): Promise<void>;
  answerQuestion(chatId: string, answer: QuestionAnswer): Promise<void>;
  dismissQuestion(chatId: string, requestId: string): Promise<void>;
}

export interface CheckpointsApi {
  list(chatId: string): Promise<readonly ChatCheckpoint[]>;
  diff(chatId: string, fromTurnNumber: number, toTurnNumber: number): Promise<string>;
  /** What a rewind to this checkpoint can do now, and why not. Read it before you offer the choice. */
  rewindOptions(chatId: string, checkpointId: string): Promise<RewindOptions>;
  /**
   * Goes back to a checkpoint. `restoreFiles: false` changes only the conversation.
   * With files it needs `RewindOptions.changes.fingerprint`, and refuses when the worktree changed after that look.
   * It also refuses when `RewindOptions.otherEdits` is not empty, unless `discardOtherEdits` is true.
   */
  rewind(
    chatId: string,
    input: { readonly checkpointId: string; readonly restoreFiles: boolean; readonly fingerprint?: string; readonly discardOtherEdits?: boolean },
  ): Promise<void>;
}

export interface RewindOptions {
  readonly conversation: boolean;
  readonly files: boolean;
  /** Why the conversation or the files cannot go back. */
  readonly reason: string | null;
  /** The same as `reason`, for code. */
  readonly reasonCode: RefusalReason | null;
  /** Files that changed after the last checkpoint, so not by a finished turn. A rewind with files deletes these changes. */
  readonly otherEdits: readonly string[];
  /**
   * Every file that a rewind with files changes now, whoever wrote it. `files` holds the first 500 of `total`.
   * `null` when the files cannot go back. Empty when the worktree is gone: T3 makes it again.
   */
  readonly changes: { readonly files: readonly RewindFile[]; readonly total: number; readonly fingerprint: string } | null;
}

/** changed: gets its old content. deleted: did not exist then. restored: comes back. A rename is one deleted and one restored. */
export interface RewindFile {
  readonly path: string;
  readonly kind: "changed" | "deleted" | "restored";
}

/** Why a rewind, or the move to or the removal of a worktree is refused. The error has it in `reason`. */
export type RefusalReason =
  | "archived"
  | "running"
  | "nothing_after"
  | "no_session"
  | "cli_unsupported"
  | "project_folder"
  | "no_file_checkpoint"
  | "other_folder"
  | "other_repositories"
  | "in_use"
  | "check_failed" // Git could not read the worktree.
  | "changed_since_check"
  | "other_edits"
  | "unrestored" // The conversation went back, but some files did not.
  | "dirty"
  | "not_a_worktree"
  | "t3_refused"; // T3 gave another reason. Only the message says it.

export interface WorktreeSettings {
  /** Empty: T3's own folder. */
  readonly directory: string;
  /** Start from the newest commit of the branch on its remote. */
  readonly startFromRemote: boolean;
  /** `null`: no choice, so the project decides, and without a project choice all of them. */
  readonly submodules: "recursive" | "top-level" | "none" | null;
  /** Where a new chat works. `null`: no choice, so the project's `t3.json` decides, and without one the project folder itself. */
  readonly envMode: "local" | "worktree" | null;
}

export interface LayoutCommand {
  readonly kind: "create" | "remove";
  readonly command: string;
  readonly approved: boolean;
}

/** One stage of a worktree setup, as T3 tracks it. The times are ISO dates. */
export interface WorktreeSetupStage {
  readonly id: "check-project" | "fetch" | "checkout" | "submodules" | "setup-script" | "agent";
  readonly status: "pending" | "running" | "done" | "skipped" | "warning" | "failed";
  readonly startedAt: string | null;
  readonly endedAt: string | null;
  /** 0 to 100. Only Git's checkout gives it. */
  readonly percent: number | null;
  /** The words of Git, or the item in work. For a failed stage, the raw error. */
  readonly detail: string | null;
  /** The last output lines of the setup script. */
  readonly tail: readonly string[];
}

export interface WorktreeSetupProgress {
  readonly phase: "running" | "done" | "failed" | "cancelled";
  readonly error: string | null;
  readonly startedAt: string;
  readonly endedAt: string | null;
  readonly scriptName: string | null;
  readonly stages: readonly WorktreeSetupStage[];
}

export interface WorktreesApi {
  listRefs(folder: string): Promise<ReadonlyArray<{ readonly name: string; readonly isRemote: boolean; readonly current: boolean; readonly isDefault: boolean; readonly worktreePath: string | null }>>;
  create(input: { readonly folder: string; readonly baseRef: string; readonly branch?: string }): Promise<{ readonly path: string; readonly branch: string | null }>;
  remove(input: { readonly folder: string; readonly path: string; readonly force: boolean }): Promise<void>;
  /** Changed or new files, and the chats that work in the folder or below it, also archived ones. T3 does not remove a worktree with chats. */
  info(path: string): Promise<{ readonly dirty: boolean; readonly chats: ReadonlyArray<{ readonly id: string; readonly title: string; readonly archived: boolean }> }>;
  /**
   * The chat works in another worktree of its project from its next turn on. `path` can also be the project folder.
   * Files stay where they are. A chat that works is refused (`running`).
   */
  move(chatId: string, path: string): Promise<void>;
  /** T3's fast checkout for new worktrees. With `on` it changes the setting first. */
  fastCheckout(on?: boolean): Promise<boolean>;
  /** The general settings of new worktrees. Worktrees that exist stay where they are. */
  settings(): Promise<WorktreeSettings>;
  changeSettings(change: Partial<WorktreeSettings>): Promise<WorktreeSettings>;
  /** Where a new chat of the folder works, by T3's own rules: the project's choice, the general one, then the project's `t3.json`. */
  newChatMode(folder: string): Promise<"local" | "worktree">;
  /** The commands with which the project's own `t3.json` makes and removes worktrees. T3 runs only approved ones. Empty when it has none. */
  layoutCommands(folder: string): Promise<readonly LayoutCommand[]>;
  /** `command` is the text that the user saw: T3 approves no other text. `null` takes the approval back. */
  approveLayoutCommand(input: { readonly folder: string; readonly kind: LayoutCommand["kind"]; readonly command: string | null }): Promise<readonly LayoutCommand[]>;
  /** Progress of a worktree that `threads.create` started. */
  watchSetup(chatId: string, onChange: (state: WorktreeSetupProgress) => void, onError?: (error: LocalChatError) => void): Unsubscribe;
  /** Stops the setup. False: it ended before. */
  cancelSetup(chatId: string): Promise<boolean>;
}

export interface ModelInfo {
  readonly id: string;
  readonly name: string;
  readonly options: ReadonlyArray<{
    readonly id: string;
    readonly label: string;
    readonly type: "select" | "boolean";
    readonly choices: ReadonlyArray<{ readonly id: string; readonly label: string; readonly isDefault: boolean }>;
    readonly current?: string | boolean;
    /** `mode` is the CLI's own session mode. Some of its choices skip permission requests. */
    readonly role?: "reasoning" | "mode";
  }>;
  readonly isDefault?: boolean;
  /** The service that runs the model, for a CLI with more than one. */
  readonly service?: string;
  /** The model takes a voice recording as it is. */
  readonly acceptsAudio?: boolean;
}

/** One CLI account with its models. `null` means that the CLI says it only when a session starts. */
export interface CliInfo {
  readonly account: string;
  readonly driver: string;
  readonly name: string;
  readonly enabled: boolean;
  readonly installed: boolean;
  /** `steer` joins the running turn. When false, T3 stops the turn and starts again with the new message. */
  readonly steer: boolean | null;
  /** When false, the CLI gets a path to the picture instead of the picture. */
  readonly images: boolean | null;
  readonly planMode: boolean | null;
  readonly replySuggestions: boolean | null;
  /** Accounts of one `driver` with the same value continue each other's sessions. Another account gets only the text. */
  readonly continuation: string | null;
  /** The services behind `models`, in order. `unavailable`: the CLI's reason why no model of it runs now. */
  readonly services: ReadonlyArray<{ readonly name: string; readonly unavailable: string | null }>;
  /** Models that the CLI has only after an update. They are not in `models`. */
  readonly needsUpdate: ReadonlyArray<{ readonly id: string; readonly name: string; readonly minVersion: string }>;
  readonly models: readonly ModelInfo[];
}

export interface ChatSettings {
  /** The mode of a chat that names none: an imported session, or a chat that an agent starts. */
  readonly permissionMode: PermissionMode;
  /** When T3 compacts an idle Claude chat: before its next message, before the prompt cache ends, or never. */
  readonly idleCompaction: "onReturn" | "beforeCacheExpires" | "off";
  /** Whether a CLI compacts a chat beside the turn, without a wait. */
  readonly backgroundCompaction: boolean;
  /** How an answer comes to the screen: the whole answer at its end, or one paragraph after the other. */
  readonly responseStreaming: "turn" | "paragraph";
  /** Whether a chat that an update, a crash or a restart stopped goes on by itself. */
  readonly continueAfterRestart: boolean;
  /** Whether an agent can report a problem with its tools: never, when the user asks, or by itself. */
  readonly agentReports: "off" | "on-request" | "auto";
}

export interface ChatSettingsApi {
  get(): Promise<ChatSettings>;
  /** Changes the given settings only, and gives all of them back. */
  change(settings: Partial<ChatSettings>): Promise<ChatSettings>;
}

/** One choice of the Snooze menu. `time` is a local "HH:MM"; a weekday is the next one after today. */
export type SnoozeChoice =
  | { readonly kind: "after"; readonly minutes: number }
  | {
      readonly kind: "at";
      readonly day: "today" | "tomorrow" | "sunday" | "monday" | "tuesday" | "wednesday" | "thursday" | "friday" | "saturday";
      readonly time: string;
    };

export interface ChatListSettings {
  /** Days with nothing new before a chat is done by itself, 1 to 90. Null: never. */
  readonly doneAfterDays: number | null;
  /** A merged or closed pull request marks its chat as done. */
  readonly doneOnMerge: boolean;
  /** A chat with an open pull request is not done by itself. */
  readonly keepWithPullRequest: boolean;
  /** A chat that stops at a usage limit is snoozed until the limit resets. */
  readonly snoozeAtLimit: boolean;
  /** At most eight. */
  readonly snoozeChoices: readonly SnoozeChoice[];
  /** While `hideTagged` is on, the list leaves out each chat with one of `hiddenTags`. */
  readonly hideTagged: boolean;
  readonly hiddenTags: readonly string[];
}

/** A skill that a CLI reports for an account. */
export interface CliSkill {
  readonly name: string;
  /** The name for people. */
  readonly label: string;
  readonly description: string;
  /** Who gave it, in the CLI's own word, such as `user` or `project`. */
  readonly scope: string | null;
}

/** The skills that the user switched off for every agent, by name. The skill's file stays as it is. */
export interface SkillsApi {
  /** The skills that a message of this account can name, also those of the folder. Skills that are off are not in it. */
  list(account: string, folder?: string): Promise<readonly CliSkill[]>;
  /** The names that are off. A name counts in any letter case. */
  disabled(): Promise<string[]>;
  /** Switch a skill for every chat, and give the names that are off now. An agent sees it from its next start. */
  setEnabled(name: string, enabled: boolean): Promise<string[]>;
  /** The skills that one folder switches itself, by name. A skill that is not there follows the general switch. */
  ofFolder(folder: string): Promise<Record<string, boolean>>;
  /** `on: null` makes the folder follow the general switch again. Returns the switches of the folder. */
  setOfFolder(choice: { readonly folder: string; readonly name: string; readonly on: boolean | null }): Promise<Record<string, boolean>>;
}

export interface ChatOrderKeys {
  /** The `orderKey` that each chat of the list has now. The next chat list can come after this answer. */
  readonly keys: Readonly<Record<string, string>>;
  /** T3 had no free key between two chats, so it also gave new keys to chats that did not move. */
  readonly rewritten: boolean;
}

export interface OrganiseApi {
  /**
   * Puts the chats in this order, the pinned ones and the others each for itself. With `movedIds`, only
   * these chats move and the list only tells where to, so an old list does not undo the move of another window.
   */
  setOrder(chatIds: readonly string[], movedIds?: readonly string[]): Promise<ChatOrderKeys>;
  /** As `setOrder`, for an order from before the engine kept it: an order that the engine has already stays. */
  adoptOrder(chatIds: readonly string[]): Promise<ChatOrderKeys>;
  /** T3 refuses to end a chat that works, waits for an answer or has a queued message. */
  setDone(chatId: string, done: boolean): Promise<void>;
  /** Whether the engine may mark the chat as done by itself, by the rules in the settings. */
  setAutoDone(chatId: string, on: boolean): Promise<void>;
  /** Hides the chat until an ISO time. Without a time it comes back now. */
  snooze(chatId: string, until?: string): Promise<void>;
  /** Puts the chat into the group of this name, new or not. Without a name it leaves its group. */
  setGroup(chatId: string, name?: string): Promise<void>;
  setTag(chatId: string, tag: string, tagged: boolean): Promise<void>;
  settings(): Promise<ChatListSettings>;
  /** Changes the given settings only, and gives all of them back. */
  changeSettings(settings: Partial<ChatListSettings>): Promise<ChatListSettings>;
}

/** How T3 writes texts, for all projects. */
export interface TextRules {
  readonly titleInstructions: string;
  /** Writes commit messages and pull request texts. Null: the model that writes the other texts. */
  readonly commitModel: ModelChoice | null;
  readonly commitStyle: {
    /** `instructions` counts only with `custom`. */
    readonly mode: "repo_conventions" | "conventional_commits" | "custom";
    readonly instructions: string;
    /** Follow the pull request template of the repository. */
    readonly useTemplates: boolean;
  };
  /** `static`: prefix and a short name. `semantic`: feat/, fix/ and so on. `custom`: by `branchInstructions`. */
  readonly branchMode: "static" | "semantic" | "custom";
  readonly branchPrefix: string;
  readonly branchInstructions: string;
  /** Keeps the default branch current while the folder has no local changes and no local commits. */
  readonly autoPull: boolean;
  /** Takes the co-author lines of agents out of the message when a pull request merges. */
  readonly removeAgentCredits: boolean;
}

/** A model API of the user that only writes texts. Its id is an `account` in a `ModelChoice`. */
export interface TextGeneratorInfo {
  readonly id: string;
  /** Null: the user gave no name. */
  readonly name: string | null;
  readonly kind: "openaiCompatible" | "anthropic";
  readonly url: string;
  /** The key itself never leaves the engine. */
  readonly hasKey: boolean;
  readonly enabled: boolean;
  /** Empty while it is off, and when the API did not answer. */
  readonly models: ReadonlyArray<{ readonly id: string; readonly name: string }>;
  /** The API did not give its models. */
  readonly failed: boolean;
}

export interface TextGeneratorInput {
  /** Without an id it is a new one. */
  readonly id?: string;
  readonly name?: string;
  readonly kind: TextGeneratorInfo["kind"];
  readonly url: string;
  /** Without a key the stored one stays, but only for the same address. */
  readonly key?: string | SecretReference;
}

export interface TextGenerationApi {
  /** `choices`: the accounts and models that can write texts. T3 uses another ready account when the chosen one cannot. */
  get(): Promise<{
    readonly model: ModelChoice;
    readonly choices: ReadonlyArray<{ readonly account: string; readonly models: readonly string[] }>;
  }>;
  set(model: ModelChoice): Promise<void>;
  rules(): Promise<TextRules>;
  /** Changes the given rules only, and gives all of them back. */
  changeRules(change: Partial<TextRules>): Promise<TextRules>;
  generators(): Promise<readonly TextGeneratorInfo[]>;
  /** Asks the API for its models first. `refused`: the API did not accept the address or the key, and nothing is stored. */
  saveGenerator(generator: TextGeneratorInput): Promise<readonly TextGeneratorInfo[]>;
  setGeneratorEnabled(id: string, enabled: boolean): Promise<readonly TextGeneratorInfo[]>;
  removeGenerator(id: string): Promise<readonly TextGeneratorInfo[]>;
  /** One model answers a very short text. Gives the id of that model. */
  testGenerator(id: string): Promise<string>;
}

/** The rules that a project can replace. */
export interface ProjectRules extends TextRules, Pick<ChatListSettings, "doneAfterDays" | "doneOnMerge" | "keepWithPullRequest"> {
  readonly textModel: ModelChoice;
  /** The model of the review guides. Null: the one of the other texts. */
  readonly guideModel: ModelChoice | null;
  readonly guideInstructions: string;
  /** The mode of a new chat. */
  readonly permissionMode: PermissionMode;
  readonly responseStreaming: ChatSettings["responseStreaming"];
  readonly continueAfterRestart: ChatSettings["continueAfterRestart"];
  readonly startFromRemote: WorktreeSettings["startFromRemote"];
  readonly submodules: WorktreeSettings["submodules"];
  /** A project can replace this with a place, and not with `null`. */
  readonly envMode: WorktreeSettings["envMode"];
  readonly worktreeCleanup: WorktreeCleanupRules;
  /** Whether each account can work in the project, by the account's id. A change replaces only the accounts that it names. */
  readonly accounts: Readonly<Record<string, boolean>>;
}

/** The clean-up rules that count for worktrees. */
export type WorktreeCleanupRules = Omit<CleanupRules, "browserFilesAfterDays" | "logsAfterDays" | "oldToolCalls">;

export interface ProjectRulesState {
  /** What counts in this project. */
  readonly rules: ProjectRules;
  /** The rules that the project replaces. The others follow the general ones. */
  readonly own: ReadonlyArray<keyof ProjectRules>;
}

export interface ProjectRulesApi {
  get(folder: string): Promise<ProjectRulesState>;
  /** `reset`: these rules follow the general ones again. */
  change(folder: string, change: { readonly set?: Partial<ProjectRules>; readonly reset?: ReadonlyArray<keyof ProjectRules> }): Promise<ProjectRulesState>;
}

export interface KeyRule {
  readonly command: string;
  /** Lower case parts, for example `mod+shift+d`. `mod` is Command on a Mac and Ctrl elsewhere. */
  readonly key: string;
  /** Where the keys work, for example `!terminalFocus`. Empty: everywhere. `false`: the command has no keys. */
  readonly when: string;
}

export type KeyCondition =
  | { readonly type: "identifier"; readonly name: string }
  | { readonly type: "not"; readonly node: KeyCondition }
  | { readonly type: "and" | "or"; readonly left: KeyCondition; readonly right: KeyCondition };

export interface KeyBinding extends KeyRule {
  /** `when`, parsed. */
  readonly condition?: KeyCondition;
  /** The user made or changed it. */
  readonly custom: boolean;
  /** The default that a changed binding took the place of. */
  readonly original?: KeyRule;
}

export interface KeyBindings {
  /** The last one that matches a key press wins. */
  readonly bindings: readonly KeyBinding[];
  /** The user's file has rules that T3 cannot read. */
  readonly broken: boolean;
}

export interface KeybindingsApi {
  list(): Promise<KeyBindings>;
  /** Adds a rule, or puts it in the place of `replace`. */
  set(rule: KeyRule, replace?: KeyRule): Promise<KeyBindings>;
  /** Removes a rule of the user. The defaults of a command with no rule left come back. */
  remove(rule: KeyRule): Promise<KeyBindings>;
  /** Tells the shortcuts of now, and again after each change, also one in another window or in T3's file. */
  watch(onChange: (bindings: KeyBindings) => void, onError: (error: LocalChatError) => void): Unsubscribe;
}

export type ActivityPolicy = "balanced" | "performance" | "battery-saver";

/** How often T3 works in the background: Git refreshes and checks of the accounts. */
export interface BackgroundActivity {
  readonly level: ActivityPolicy | "custom";
  /** When T3 pauses this work. It is `level`, unless the level is `custom`. */
  readonly policy: ActivityPolicy;
  /** 0: T3 does not fetch by itself. */
  readonly gitFetchSeconds: number;
  readonly accountCheckSeconds: number;
  readonly powerCheckSeconds: number;
  readonly idlePowerCheckSeconds: number;
  readonly pauseWhenLocked: boolean;
  readonly pauseOnLowPower: boolean;
  /** The low power mode of the computer that shows the window. Only the desktop app on a Mac and on Linux knows it. */
  readonly pauseOnClientLowPower: boolean;
  readonly pauseOnBattery: boolean;
}

/** Skynet's color variables (`--background`), each a solid `#rrggbb`. */
export type AgentThemeColors = Readonly<Record<string, string>>;

/** The look that an agent set last. Skynet applies each set once: later choices of the user stay. */
export interface AgentTheme {
  /** T3's id of the theme. Empty: the app's own look. */
  readonly id: string;
  /** When the agent set the colors. Empty: never. */
  readonly setAt: string;
  /** Null: the app's own colors, or a theme that is not there (see `missing`). A mode without colors is null. */
  readonly colors: { readonly label: string; readonly light: AgentThemeColors | null; readonly dark: AgentThemeColors | null } | null;
  /** The theme's own style sheet, without the declarations that can load a file. The page must still not trust it. */
  readonly css: string;
  /** Changes with the theme's background picture, which `background` gives. Empty: none. */
  readonly background: string;
  readonly missing: boolean;
  /** Empty: the agent set no mode. */
  readonly appearance: "" | "light" | "dark" | "system";
  readonly appearanceSetAt: string;
  /** The items of a chat row for each of T3's lines (`top`, `middle`, `bottom`, `hidden`). Empty: the standard row. */
  readonly rowLayout: Readonly<Record<string, readonly string[]>>;
  /** Empty: the agent set no row. */
  readonly rowLayoutSetAt: string;
}

export interface AgentThemeApi {
  /** The background picture beside a theme that an agent wrote. `not_found` when there is none. */
  background(themeId: string): Promise<MediaFile>;
  /** The current look first, then each change. */
  watch(onChange: (theme: AgentTheme) => void, onError: (error: LocalChatError) => void): () => void;
}

/** A word that dictation writes in one spelling. `aliases`: what the recogniser writes instead. */
export interface VoiceWord {
  readonly term: string;
  readonly aliases: readonly string[];
}

export interface VoiceWordsApi {
  /** With a folder: the words of that folder only, which come on top of the general ones. */
  list(folder?: string): Promise<readonly VoiceWord[]>;
  /** Replaces the whole list: 100 words, 8 aliases each, 50 characters each. `invalid` when a spelling is in it twice. */
  save(words: readonly VoiceWord[], folder?: string): Promise<readonly VoiceWord[]>;
}

/** The companies that turn speech into text with the user's own key. */
export type SpeechCompany = "openai" | "xai" | "openrouter" | "elevenlabs";

export interface SpeechDownload {
  readonly state: "downloadable" | "downloading" | "verifying" | "installed";
  /** Bytes. */
  readonly size: number;
  readonly downloaded: number | null;
  /** The file outside T3's own folder. Its removal leaves the file on the disk. */
  readonly linkedFrom: string | null;
  /** The last download or its check stopped without the user. */
  readonly failed: boolean;
}

export interface SpeechModel extends SpeechDownload {
  readonly id: string;
  readonly name: string;
  readonly languages: readonly string[];
  readonly recommended: boolean;
  /** It writes the words while the user talks. */
  readonly live: boolean;
  readonly translates: boolean;
  readonly active: boolean;
}

export type SpeechKeepLoaded = "never" | "immediately" | "min_2" | "min_5" | "min_10" | "min_15" | "hour_1";

/** `unsupported`: this T3 server has no speech models of its own, and the companies still work. */
export type SpeechEngine =
  | { readonly kind: "unsupported" }
  | {
      readonly kind: "ready";
      readonly acceleration: string;
      readonly devices: ReadonlyArray<{ readonly id: string; readonly name: string }>;
      /** How long a model stays in memory after its last use. */
      readonly keepLoaded: SpeechKeepLoaded;
      readonly models: readonly SpeechModel[];
    };

export interface SpeechOptions {
  /** `auto`, or a language code. */
  readonly language: string;
  readonly removeHesitation: boolean;
  readonly skipSilence: boolean;
  readonly toEnglish: boolean;
  /** The word that the user says before a correction. */
  readonly correctionWord: string;
}

export type SpeechSignInStatus = "pending" | "signed-in" | "rejected" | "unavailable" | "expired";

export interface SpeechApi {
  engine(): Promise<SpeechEngine>;
  /** Comes back at once. `engine` tells how far the download is. T3 uses the new model by itself when it had none. */
  downloadModel(model: string): Promise<SpeechEngine>;
  cancelDownload(model: string): Promise<SpeechEngine>;
  removeModel(model: string): Promise<SpeechEngine>;
  useModel(model: string): Promise<SpeechEngine>;
  /** A model file, or a folder with such files. They stay where they are. */
  linkModels(path: string): Promise<SpeechEngine>;
  /** `auto`, `cpu`, or `gpu:` with the id of a device. */
  setAcceleration(acceleration: string): Promise<SpeechEngine>;
  setKeepLoaded(time: SpeechKeepLoaded): Promise<SpeechEngine>;
  /** Loads the model before the first words, or takes it out of the memory. */
  prepare(): Promise<void>;
  unload(): Promise<void>;

  /** Which companies have a key. The key itself never comes back. */
  keys(): Promise<Readonly<Record<SpeechCompany, boolean>>>;
  saveKey(company: SpeechCompany, key: string): Promise<void>;
  removeKey(company: SpeechCompany): Promise<void>;
  /** The browser brings the sign-in back to the engine by itself. With `byCode` OpenRouter shows a code to paste. Valid for 10 minutes. */
  startSignIn(byCode?: boolean): Promise<{ readonly url: string; readonly state: string }>;
  /** How far the sign-in is that the browser brings back. */
  signInStatus(state: string): Promise<SpeechSignInStatus>;
  /** `refused` with the reason `expired`, `rejected` or `unavailable`. */
  finishSignIn(input: { readonly state: string; readonly code: string }): Promise<void>;
  openRouterModels(): Promise<ReadonlyArray<{ readonly id: string; readonly name: string }>>;

  /**
   * A finished recording: 16 kHz, one channel, 16 bit. With a company the audio leaves this computer.
   * `refused` has a reason: missing-key, rejected-key, rate-limit, model-unavailable, unavailable, speech_busy, invalid_audio...
   */
  transcribe(take: { readonly by: "engine" | SpeechCompany; readonly model?: string; readonly options: SpeechOptions; readonly data: Uint8Array }): Promise<{ readonly text: string }>;
  /** Words while the user talks. The engine's own models only: T3 sends a company the finished recording. */
  startLive(options: SpeechOptions): Promise<{ readonly id: string }>;
  /** `committed` never changes again. */
  sendLive(part: { readonly id: string; readonly data: Uint8Array }): Promise<{ readonly committed: string; readonly tentative: string }>;
  finishLive(id: string): Promise<{ readonly text: string }>;
  stopLive(id: string): Promise<void>;

  /** The model that cleans up the words. Null: the model that writes the short texts. */
  cleanUpModel(): Promise<{ readonly model: ModelChoice | null }>;
  setCleanUpModel(model?: ModelChoice): Promise<void>;
  /** Sends the words and the text of the message box to that model, and never audio. Empty instructions are T3's own. */
  cleanUp(input: { readonly text: string; readonly draft: string; readonly at: number; readonly instructions: string; readonly correctionWord: string }): Promise<{ readonly text: string }>;
}

/** `engine`: a voice model on this computer. OpenAI has no voices in T3. */
export type VoiceSource = "engine" | "xai" | "openrouter" | "elevenlabs";

export interface VoiceCatalog {
  readonly defaultModel: string;
  readonly choosesModel: boolean;
  /** The list did not load, for example because the key is not there. */
  readonly failed: boolean;
  /** The words get their real times. Else the place in the text is an estimate. */
  readonly exactWords: boolean;
  /** The model that finds the times of the words. Its licence is for non-commercial use only. */
  readonly wordTiming: SpeechDownload | null;
  readonly models: ReadonlyArray<{
    readonly id: string;
    readonly name: string;
    readonly languages: readonly string[];
    readonly recommended: boolean;
    readonly voices: ReadonlyArray<{ readonly id: string; readonly name: string }>;
    /** The voice reads at the wanted speed by itself. Else the player changes the speed. */
    readonly setsSpeed: boolean;
    readonly download: SpeechDownload | null;
  }>;
}

export interface ReadAloudApi {
  /** The words of each TeX formula, made on this computer. Null where the engine cannot read the TeX. */
  math(input: { readonly formulas: ReadonlyArray<{ readonly tex: string; readonly display: boolean }>; readonly language: string }): Promise<{ readonly words: ReadonlyArray<string | null> }>;
  voices(source: VoiceSource): Promise<VoiceCatalog>;
  /** Comes back at once. `voices` tells how far it is. The id `word-timing` is the model for the times of the words. */
  downloadModel(model: string): Promise<VoiceCatalog>;
  cancelDownload(model: string): Promise<VoiceCatalog>;
  removeModel(model: string): Promise<VoiceCatalog>;
  linkModels(path: string): Promise<VoiceCatalog>;
  prepare(model: string): Promise<void>;
  /** Makes the sound of a text of 32,000 characters or less. With a company the text leaves this computer. */
  start(input: { readonly source: VoiceSource; readonly text: string; readonly model: string; readonly voice: string; readonly speed: number; readonly language: string; readonly from?: number }): Promise<{ readonly id: string }>;
  /** The next part of the MP3. Waits until there is one. */
  audio(id: string): Promise<{ readonly base64: string; readonly done: boolean }>;
  /** The words from `after` on, with their times. Waits until there are new ones. */
  timings(input: { readonly id: string; readonly after: number }): Promise<{
    readonly words: ReadonlyArray<{ readonly start: number; readonly end: number; readonly startSeconds: number; readonly endSeconds: number }>;
    readonly done: boolean;
    readonly seconds: number | null;
  }>;
  stop(id: string): Promise<void>;
}

export interface WindowActivity {
  /** One id for each open page, so that two windows do not replace each other. */
  readonly window: string;
  readonly visible: boolean;
  readonly focused: boolean;
  /** The user did something in the last 2 minutes. */
  readonly active: boolean;
  /** The low power mode of the computer that shows the window. Missing: the page cannot know it. */
  readonly lowPower?: boolean;
}

export interface KeepAwakeApi {
  /** Whether T3 stops the computer from going to sleep while a chat works. */
  set(on: boolean): Promise<void>;
  activity(): Promise<BackgroundActivity>;
  setActivity(choice: { readonly level: ActivityPolicy } | (BackgroundActivity & { readonly level: "custom" })): Promise<BackgroundActivity>;
  /** Tells T3 that a window of Skynet is there. Without this, T3 does none of its background work. T3 forgets it after 2 minutes. */
  seen(client: WindowActivity): Promise<void>;
  /** The last time that T3 could not answer, for a few minutes after it. `load`: the load of the processors, only when it was more than they can do. */
  lastFreeze(): Promise<{ readonly at: string; readonly seconds: number; readonly load: number | null; readonly cores: number } | null>;
  /** What this computer has too little of now, and the agents that use the most. Null: it has enough. */
  load(): Promise<HostLoad | null>;
}

export interface HostLoad {
  /** The most urgent first. `since`: when it began, in milliseconds; null when T3 does not tell it. */
  readonly problems: ReadonlyArray<{ readonly kind: "memory" | "disk" | "cpu" | "io"; readonly since: number | null }>;
  readonly diskFreeBytes: number | null;
  /** The memory of all agents and their tools. Only macOS tells it. */
  readonly agentsMemoryBytes: number | null;
  readonly rankedBy: "memory" | "cpu";
  /** The heaviest first. `chatId` null: more than one chat uses the process. */
  readonly agents: ReadonlyArray<{ readonly chatId: string | null; readonly agent: string; readonly memoryBytes: number; readonly cpuCores: number | null }>;
  /** The chats whose agent makes the computer slow. */
  readonly heavyChats: readonly string[];
}

/** The load of a linked computer. `movedChat` takes the ids of its chats. */
export interface LinkedLoad {
  readonly environmentId: string;
  readonly name: string;
  readonly load: HostLoad;
  /** The names of the chats in `load`, by their ids. */
  readonly titles: Readonly<Record<string, string>>;
}

export interface SlashCommandsApi {
  /** The commands of the account's CLI, with those of the folder. `more`: the CLI still finds some, so ask again soon. */
  list(account: string, folder?: string): Promise<{
    readonly commands: ReadonlyArray<{ readonly name: string; readonly description: string; readonly hint: string }>;
    readonly more: boolean;
  }>;
}

/** Model ids of one account. */
export interface ModelLists {
  readonly favorites: readonly string[];
  readonly hidden: readonly string[];
  readonly order: readonly string[];
}

export interface ModelsApi {
  list(account: string): Promise<readonly ModelInfo[]>;
  /** Every CLI account that T3 knows, with its models. */
  listClis(): Promise<readonly CliInfo[]>;
  /** The name of a model that may leave the computer: the one in the vendor's own list, else `custom:<driver>`. A name that the user or a gateway chose is private. */
  publicName(account: string, model: string): Promise<string>;
  /** What the user keeps for every chat: the favourites, and the model of a new chat (`null`: none). */
  preferences(): Promise<{
    readonly favorites: ReadonlyArray<{ readonly account: string; readonly model: string }>;
    readonly defaultModel: ModelChoice | null;
    /** Null: a new chat keeps the default model, also when its account has no usage left. */
    readonly fallbackModel: ModelChoice | null;
  }>;
  setFavorite(account: string, model: string, favorite: boolean): Promise<void>;
  /** The favourites, hidden models and order of every account that has some. Null: nobody chose yet, so `copyLists` works. */
  lists(): Promise<{
    readonly favorites: ReadonlyArray<{ readonly account: string; readonly model: string }> | null;
    readonly accounts: ReadonlyArray<{ readonly account: string; readonly hidden: readonly string[]; readonly order: readonly string[] }> | null;
  }>;
  /** Replaces the given lists of one account and keeps the others. */
  setLists(account: string, lists: Partial<ModelLists>): Promise<void>;
  /** Takes the lists of an app that kept them before. T3 ignores each kind that somebody chose in the meantime. */
  copyLists(lists: ReadonlyArray<ModelLists & { readonly account: string }>): Promise<void>;
  /** Without a model, there is no default. */
  setDefault(model?: ModelChoice | null): Promise<void>;
  /** The model of a new chat while the account of the default model has no usage left. */
  setFallback(model?: ModelChoice | null): Promise<void>;
  /** The model that a new chat starts with: the one of the project, else the general one. `usedUp`: that account has no usage left, so it is the fallback model. */
  forNewChat(folder?: string | null): Promise<{
    readonly model: ModelChoice | null;
    readonly usedUp: { readonly account: string; readonly resetsAt: string | null } | null;
  }>;
}

/** The command that runs when a chat with a worktree is done. */
export interface SettleAction {
  /** At most 24 lower-case letters, digits and dashes. */
  readonly id: string;
  readonly name: string;
  readonly command: string;
}

/** The command that runs in each new worktree of a chat. */
export interface SetupAction extends SettleAction {
  /** The first turn starts only after the command ends. */
  readonly waits: boolean;
}

export interface CloneSource {
  /** The folder that gets the new one. The user picked it. */
  readonly folder: string;
  readonly url: string;
  /** The code host's id and the repository's name on it, when the user did not give an address. */
  readonly service?: string;
  readonly repository?: string;
  /** The new folder below `folder`. Default: a name from the address. */
  readonly name?: string;
}

export interface RepositoryClone {
  /** The id of the project that the clone makes. */
  readonly id: string;
  readonly folder: string;
  readonly name: string;
  readonly phase: "running" | "done" | "failed" | "cancelled";
  readonly stage: "connecting" | "counting" | "receiving" | "resolving" | "checkout";
  readonly percent: number | null;
  /** Git said nothing for a while. */
  readonly stalled: boolean;
  readonly error: string | null;
}

export interface CloneSettings {
  /** The folder that a clone goes into by default. Null: none. */
  readonly folder: string | null;
  /** The folder of the host and of the owner come before the repository's. */
  readonly byOwner: boolean;
}

export interface ProjectRepository {
  readonly name: string;
  readonly path: string;
  readonly state: "git" | "plain" | "missing";
  /** T3 found it inside the project folder. The user did not add it, and cannot take it off. */
  readonly found: boolean;
  readonly hasCommits: boolean;
}

type NamedFolder = { readonly name: string; readonly path: string };

export interface ProjectsApi {
  lookupRepository(input: { readonly service: string; readonly repository: string }): Promise<{ readonly name: string; readonly url: string; readonly sshUrl: string }>;
  cloneSettings(): Promise<CloneSettings>;
  changeCloneSettings(change: { readonly folder?: string; readonly byOwner?: boolean }): Promise<CloneSettings>;
  /** The full path that `clone` makes. */
  cloneFolder(source: CloneSource): Promise<string>;
  /** Starts it. `watchClones` tells the rest. T3 refuses a folder that has files. */
  clone(source: CloneSource): Promise<{ readonly id: string; readonly folder: string }>;
  /** Stops it and empties its folder. False: it ended before. */
  cancelClone(id: string): Promise<boolean>;
  /** Empties the folder of a clone that failed or stopped, and starts again. */
  retryClone(id: string): Promise<boolean>;
  /** Takes a clone that failed or stopped off the list, and empties its folder. */
  removeClone(id: string): Promise<void>;
  watchClones(onChange: (clones: readonly RepositoryClone[]) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** The repositories beside the project's own folder. */
  repositories(folder: string): Promise<readonly ProjectRepository[]>;
  /** The folders of a VS Code workspace file that the project does not have yet. */
  suggestedRepositories(folder: string): Promise<readonly NamedFolder[]>;
  addRepository(folder: string, path: string): Promise<readonly ProjectRepository[]>;
  /** Takes it off the list. Its files stay. */
  removeRepository(folder: string, path: string): Promise<readonly ProjectRepository[]>;
  /** The repositories that the worktree of the chat can still get. */
  addableToWorktree(chatId: string): Promise<readonly NamedFolder[]>;
  addToWorktree(chatId: string, path: string): Promise<void>;
  /** The command of the project itself counts before the one of all projects. */
  settleActions(folder: string): Promise<{ readonly project: SettleAction | null; readonly everywhere: SettleAction | null }>;
  /** Without a folder, for all projects. T3 runs the command later, so give only one that the user saved. */
  setSettleAction(input: { readonly folder?: string; readonly action: SettleAction | null }): Promise<void>;
  /** The same two calls for the command that runs in a new worktree. */
  setupActions(folder: string): Promise<{ readonly project: SetupAction | null; readonly everywhere: SetupAction | null }>;
  setSetupAction(input: { readonly folder?: string; readonly action: SetupAction | null }): Promise<void>;
  /** The model of a new chat in this project. Null: the general one. */
  defaultModel(folder: string): Promise<ModelChoice | null>;
  setDefaultModel(input: { readonly folder: string; readonly model: ModelChoice | null }): Promise<void>;
}

export interface SuggestionsApi {
  /** `null` means that there is no suggestion now. */
  watch(
    chatId: string,
    onChange: (suggestion: { readonly turnId: string; readonly text: string } | null) => void,
    onError: (error: LocalChatError) => void,
  ): Unsubscribe;
  /** Whether T3 asks the CLIs for suggestions. With `on` it changes the setting first. */
  enabled(on?: boolean | null): Promise<boolean>;
}

export interface AccountInfo {
  readonly account: string;
  readonly driver: string;
  readonly name: string;
  readonly enabled: boolean;
  readonly installed: boolean;
  readonly version: string | null;
  /** The version on the disk. It is newer than `version` while the CLI's own server still runs the old one. Null: not known. */
  readonly installedVersion: string | null;
  /** The newest version that T3 found. Null while it does not know it. */
  readonly latestVersion: string | null;
  /** Whether `startUpdate` works for this install. */
  readonly canUpdate: boolean;
  /** The command that updates this install by hand. Null when T3 does not know it. */
  readonly updateCommand: string | null;
  /** Where the CLI keeps the account. `shadowHome`: an account of its own beside a shared folder. Null when T3 does not say it. */
  readonly folders: { readonly home: string; readonly shadowHome: string | null } | null;
  /** What T3 can do for this CLI on this computer. Null when T3 does not say it. */
  readonly setup: { readonly canSignIn: boolean; readonly canInstall: boolean; readonly help: string | null } | null;
  /** The address of the agent's picture, from the ACP registry only. */
  readonly icon: string | null;
  readonly signIn: "signed_in" | "signed_out" | "unknown";
  readonly email: string | null;
  readonly status: string;
  readonly message: string | null;
  readonly permissionModes: readonly PermissionMode[];
  /** Whether `signOut` works for this account now. An ACP agent says it only while it answers. */
  readonly canSignOut: boolean;
  /** Whether it can look through a folder before it writes. A review guide needs this. */
  readonly readsFolder: boolean;
  /** Whether a chat of it can go back to an earlier message. An edit of a sent message needs this. */
  readonly rollsBack: boolean;
  /** The user's own color for the account, as `#rrggbb`. */
  readonly color: string | null;
  /** A mark that T3 gives the CLI, such as "Early Access". */
  readonly mark: string | null;
  /** The installed version of the CLI is known to fail (`broken`) or is not supported. Null while it can be used. */
  readonly incompatible: { readonly status: "broken" | "unsupported"; readonly recommended: string | null } | null;
  /** Whether `modelServers` works: the ACP agent lets a client say where its model calls go. Null while T3 still asks the agent. */
  readonly takesModelServers: boolean | null;
  /** An address that the ACP agent asks the user to open, for example in the middle of a chat. It waits for `acceptSignInAddress`. */
  readonly signInAddress: { readonly id: string; readonly url: string; readonly message: string; readonly expiresAt: string | null } | null;
  /** Only for Cursor's own provider. `sdkMissing`: this app has no Cursor SDK, so no chat and no browser sign-in work. */
  readonly cursor: {
    readonly sdkMissing: boolean;
    /** An API key is stored. It must go before a browser sign-in. */
    readonly usesKey: boolean;
    /** The user lets T3 send the key of the account to Cursor to read its use (`setUsageAccess`). */
    readonly usageAllowed: boolean;
  } | null;
}

/** A model provider of an ACP agent, and the server that its calls go to. */
export interface ModelServer {
  readonly id: string;
  /** The protocols that the agent can use for it. */
  readonly protocols: readonly string[];
  /** The agent does not work without it, so it cannot be turned off. */
  readonly required: boolean;
  /** Null: turned off. The headers never come back. */
  readonly current: { readonly protocol: string; readonly address: string } | null;
}

/** Why a permission mode does not run in a folder: who turned it off. `settings`: T3 does not know whose they are. */
export interface ModeLimit {
  readonly mode: PermissionMode;
  readonly reason: "managed-settings" | "user-settings" | "project-settings" | "settings";
}

export type SignInStep =
  | { readonly type: "browser"; readonly url: string }
  | { readonly type: "device_code"; readonly url: string; readonly code: string }
  | { readonly type: "terminal"; readonly output: string }
  | { readonly type: "credentials"; readonly fields: ReadonlyArray<{ readonly id: string; readonly label: string; readonly secret: boolean }> }
  | { readonly type: "confirm_plaintext_storage"; readonly message: string }
  | { readonly type: "done" }
  | { readonly type: "failed"; readonly message: string };

export interface SignInSession {
  /** `terminal` text goes to the sign-in terminal; `fields` answer a `credentials` step. */
  reply(input: { readonly terminal?: string; readonly fields?: Readonly<Record<string, string>>; readonly confirm?: boolean }): Promise<void>;
  cancel(): Promise<void>;
}

export interface CliUpdate {
  /** `busy`: running work of this CLI did not end in time, or another update of it runs. */
  readonly status: "running" | "updated" | "unchanged" | "busy" | "failed";
  readonly message: string | null;
}

/** An install of a CLI by T3. Only `idle` and the last three phases are at rest. */
export interface CliInstall {
  readonly phase: "idle" | "downloading" | "extracting" | "verifying" | "succeeded" | "failed" | "cancelled";
  /** For `cancelInstall`. Null while nothing runs. */
  readonly operation: string | null;
  readonly downloadedBytes: number;
  /** Null: the size is not known. */
  readonly totalBytes: number | null;
  readonly message: string | null;
}

export interface ProvidersApi {
  list(): Promise<readonly AccountInfo[]>;
  watch(onChange: (accounts: readonly AccountInfo[]) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  refresh(account?: string): Promise<void>;
  /** Adds or replaces one account. `config` is the driver's own config object in T3's settings. */
  save(input: {
    readonly account: string;
    readonly driver: string;
    readonly name?: string;
    readonly enabled: boolean;
    readonly environment?: ReadonlyArray<{ readonly name: string; readonly value: string | SecretReference; readonly secret: boolean }>;
    readonly config?: Readonly<Record<string, unknown>>;
  }): Promise<void>;
  remove(account: string): Promise<void>;
  /** The user's answer to a CLI whose usage needs a permission (`UsageAccount.access`). */
  setUsageAccess(account: string, access: "allowed" | "denied"): Promise<void>;
  /** Stores the API key of a Cursor account and turns the account on. T3 gives the key to Cursor, and never back to a page. */
  setApiKey(account: string, key: string): Promise<void>;
  /** `#rrggbb`; without one, the account has no color. */
  setColor(account: string, color?: string | null): Promise<void>;
  /** The modes of the account that do not run in this folder. Only Claude Code's settings can turn one off. */
  modeLimits(account: string, folder: string): Promise<readonly ModeLimit[]>;
  /** Starts the agent to ask it. `refused` when the agent has no such list. */
  modelServers(account: string): Promise<readonly ModelServer[]>;
  /** Sends the provider's calls to `address`. T3 ends the agent's open sessions first. */
  setModelServer(input: {
    readonly account: string;
    readonly server: string;
    readonly protocol: string;
    readonly address: string;
    readonly headers?: Readonly<Record<string, string>>;
  }): Promise<void>;
  disableModelServer(account: string, server: string): Promise<void>;
  /** The user opened `AccountInfo.signInAddress`. False when the agent does not wait for it any more. */
  acceptSignInAddress(account: string, addressId: string): Promise<boolean>;
  /** Downloads and installs the CLI of the account (`AccountInfo.setup.canInstall`). It answers when the work starts. */
  startInstall(account: string): Promise<CliInstall>;
  cancelInstall(account: string, operation: string): Promise<CliInstall>;
  /** The install of the account, now and after each step. */
  watchInstall(account: string, onChange: (install: CliInstall) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** The ways to sign in that T3 saved but never finished. Only Codex has them. */
  unfinishedSignIns(account: string): Promise<ReadonlyArray<{ readonly id: string; readonly name: string }>>;
  /** Forgets one of `unfinishedSignIns`. T3 refuses a sign-in that is finished: use `signOut`. */
  removeSignIn(account: string, signInId: string): Promise<void>;
  /** Whether T3 itself downloaded the CLI of the account, so that `removeInstall` works. */
  canRemoveInstall(account: string): Promise<boolean>;
  /** Deletes T3's own download of the CLI, for every account that uses it. */
  removeInstall(account: string): Promise<void>;
  /** The user's order, for the move to another account at a limit. The engine forgets it when it stops. */
  setOrder(accounts: readonly string[]): Promise<void>;
  /** The ACP agents that can be added: `save` with driver `acpRegistry` and `config: { source: "registry", agentId }`. */
  searchRegistry?(query: string): Promise<ReadonlyArray<{ readonly id: string; readonly name: string; readonly version: string; readonly description: string }>>;
  /**
   * Updates the account's CLI in the background, at most once at a time. It waits for running work of the CLI.
   * `unsupported` when the engine does not know who installed the CLI.
   */
  startUpdate(account: string): Promise<CliUpdate>;
  /** The last `startUpdate` of this account. */
  updateState(account: string): Promise<CliUpdate>;
  signIn(account: string, onStep: (step: SignInStep) => void): Promise<SignInSession>;
  signOut(account: string): Promise<void>;
}

export interface UsageLimit {
  readonly account: string;
  readonly kind: "session" | "weekly" | "monthly" | "other";
  readonly label: string;
  /** The only models that it limits, or `null` for all models of the account. */
  readonly modelIds: readonly string[] | null;
  readonly usedPercent: number | null;
  readonly resetsAt: string | null;
}

export interface UsageAccount {
  readonly account: string;
  /** `ask`: T3 reads the usage only after `providers.setUsageAccess(account, "allowed")`. */
  readonly access: "allowed" | "denied" | "ask";
  /** Why T3 has no limits now. */
  readonly unavailable: string | null;
  /** Resets that the user can still use. */
  readonly resetCredits: number;
  readonly nextCreditId: string | null;
  readonly creditExpiresAt: string | null;
  /** The kinds of resets, when the CLI has more than one. Give the `creditId` of the picked one to `redeemReset`. */
  readonly resetOptions: ReadonlyArray<{
    readonly creditId: string;
    /** T3's English name, such as "Weekly reset". */
    readonly label: string;
    readonly count: number;
    readonly expiresAt: string | null;
  }>;
}

export interface UsagePricing {
  readonly status: "fresh" | "cached" | "unavailable";
  readonly fetchedAt: string | null;
  readonly knownModels: number;
}

export interface UsageSummaryInput {
  readonly sinceDay: string;
  readonly untilDay: string;
  readonly timeZone: string;
  readonly resolution?: "day" | "hour";
  readonly sinceTime?: string;
  readonly untilTime?: string;
}

/** The tokens and the cost of one model on one day or hour, from the history of the CLIs on this computer. */
export interface UsageBucket {
  readonly day: string;
  readonly hourStart: string | null;
  /** T3's name of the CLI, such as "claude" or "githubCopilot". */
  readonly provider: string;
  readonly model: string;
  readonly totals: {
    readonly uncachedInputTokens: number;
    readonly cachedInputTokens: number;
    readonly cacheCreationTokens: number;
    readonly outputTokens: number;
    readonly reasoningTokens: number;
  };
  readonly costUsd: number;
  readonly cacheSavingsUsd: number;
  readonly categoryCostUsd: { readonly input: number; readonly cacheRead: number; readonly cacheWrite: number; readonly output: number } | null;
  readonly fastCostUsd: number;
  readonly ultrafastCostUsd: number;
  readonly speedPremiumUsd: number;
  readonly costSource: string;
  readonly records: number;
  readonly unpricedRecords: number;
  readonly unpricedTokens: number;
  readonly sessions: number;
}

export interface UsageSummary {
  readonly buckets: readonly UsageBucket[];
  /** One for each history folder. */
  readonly sources: ReadonlyArray<{
    readonly provider: string;
    readonly status: "ok" | "missing" | "partial" | "failed";
    readonly scannedFiles: number;
    readonly malformedRecords: number;
    readonly sessions: number;
  }>;
  readonly pricing: UsagePricing;
  /** Accounts whose history T3 does not read before the user answers `providers.setUsageAccess`. */
  readonly accessRequests: ReadonlyArray<{ readonly account: string; readonly driver: string; readonly folders: readonly string[] }>;
}

export interface UsageApi {
  /** Scans the history of the CLIs again and waits for it. The model filter of T3's settings applies. */
  summary(input: UsageSummaryInput): Promise<UsageSummary>;
  /** Reads the public price list again. T3 does this at most once a minute. */
  refreshRates(): Promise<UsagePricing>;
  limits(): Promise<readonly UsageLimit[]>;
  accounts(): Promise<readonly UsageAccount[]>;
  /** Spends one reset of the account and cannot be undone. Call it only from the user's own click. */
  redeemReset(
    account: string,
    creditId?: string | null,
  ): Promise<{ readonly outcome: "reset" | "nothingToReset" | "noCredit" | "alreadyRedeemed"; readonly warning: string | null }>;
  context(chatId: string): Promise<{ readonly usedTokens: number | null; readonly contextWindow: number | null }>;
  prices(): Promise<UsagePrices>;
  /** `price: null` removes the own price. */
  setPrice(input: { readonly model: string; readonly price: ModelPrice | null }): Promise<UsagePrices>;
  /** Counts and prices the use of `model` as `countAs`. `null` removes the name. */
  setName(input: { readonly model: string; readonly countAs: string | null }): Promise<UsagePrices>;
}

/** `http`: an address that answers with limits. `cliproxy`: a CLIProxyAPI hub, which knows the limits of its accounts. */
export type UsageSourceKind = "http" | "cliproxy";

export interface UsageSourceAccount {
  readonly id: string;
  readonly name: string;
  /** The CLI of the account, or `null` when the source does not say it. */
  readonly driver: string | null;
  readonly plan: string | null;
  readonly limits: ReadonlyArray<Omit<UsageLimit, "account">>;
  readonly unavailable: string | null;
  readonly resetCredits: number;
  /** Give it to `redeemReset`. `null`: this account cannot be reset from here. */
  readonly nextCreditId: string | null;
  readonly creditExpiresAt: string | null;
}

export interface UsageSource {
  readonly id: string;
  /** The user's name for it, or its host. */
  readonly name: string;
  readonly label: string | null;
  readonly kind: UsageSourceKind;
  readonly url: string;
  /** The key itself never leaves T3. */
  readonly hasKey: boolean;
  readonly enabled: boolean;
  readonly checkedAt: string | null;
  /** T3's English reason why the last read failed. */
  readonly error: string | null;
  /** Providers of the hub whose limits T3 cannot read. */
  readonly unread: readonly string[];
  readonly accounts: readonly UsageSourceAccount[];
}

export interface UsageSourceInput {
  /** Without it, the source is new. */
  readonly id?: string;
  readonly name?: string;
  readonly kind: UsageSourceKind;
  readonly url: string;
  /** Empty or left out keeps the saved key while the address stays the same. */
  readonly key?: string;
}

export interface UsageSourcesApi {
  /** The saved sources with their last reading. */
  list(): Promise<readonly UsageSource[]>;
  /** Reads every enabled source now, which is also the test of a source. */
  refresh(): Promise<readonly UsageSource[]>;
  save(input: UsageSourceInput): Promise<readonly UsageSource[]>;
  setEnabled(source: string, enabled: boolean): Promise<readonly UsageSource[]>;
  remove(source: string): Promise<readonly UsageSource[]>;
  /** Spends one reset of an account of a hub and cannot be undone. Call it only from the user's own click. */
  redeemReset(
    source: string,
    account: string,
    creditId: string,
  ): Promise<{ readonly outcome: "reset" | "nothingToReset" | "noCredit" | "alreadyRedeemed"; readonly warning: string | null }>;
}

/** US dollars for a million tokens. A cache price without a value is the input price. */
export interface ModelPrice {
  readonly input: number;
  readonly output: number;
  readonly cacheRead: number | null;
  readonly cacheWrite: number | null;
}

/** The user's own prices, which win over the public list, and the models that count as another model. */
export interface UsagePrices {
  readonly prices: ReadonlyArray<ModelPrice & { readonly model: string }>;
  readonly names: ReadonlyArray<{ readonly model: string; readonly countAs: string }>;
}

export interface TerminalSession {
  write(data: string): Promise<void>;
  resize(columns: number, rows: number): Promise<void>;
  /** Stops watching. The shell keeps running. */
  detach(): void;
  /** Forgets the output. The shell keeps running. */
  clear(): Promise<void>;
  close(): Promise<void>;
}

export interface TerminalApi {
  open(
    input: { readonly chatId: string; readonly terminalId: string; readonly columns: number; readonly rows: number; readonly stopOnSettle?: boolean },
    onOutput: (
      output:
        | { readonly type: "data"; readonly data: string }
        /** Whether a program runs in the shell, and its name. T3 looks once a second. */
        | { readonly type: "activity"; readonly running: boolean; readonly command?: string }
        | { readonly type: "exit"; readonly code: number | null },
    ) => void,
  ): Promise<TerminalSession>;
}

export type ToolRelayEvent =
  /** Another port than the wanted one means that another program had it: no old token may stay valid. */
  | { readonly type: "listening"; readonly port: number }
  /** `body` is base64. */
  | { readonly type: "request"; readonly id: string; readonly method: string; readonly path: string; readonly headers: ReadonlyArray<readonly [string, string]>; readonly body: string }
  /** The CLI went away before the end of its answer. */
  | { readonly type: "gone"; readonly id: string };

/** A part of an answer. The first part has the status, the last one has `end`. `data` is base64. */
export interface ToolRelayAnswer {
  readonly id: string;
  readonly status?: number;
  readonly headers?: ReadonlyArray<readonly [string, string]>;
  readonly data?: string;
  readonly end?: boolean;
}

export interface ToolRelaySession {
  /** The SHA-256 (hex) of each valid token. It replaces the list of before. Until the first call each request gets 503. */
  allow(hashes: readonly string[]): Promise<void>;
  /** The first call for a request, which can have the `id` only, tells that the caller took it. */
  answer(part: ToolRelayAnswer): Promise<void>;
  /** Ends the open requests. The address stays and answers 503 until the next `open`. */
  detach(): void;
}

/** An address on the engine's computer for Skynet's own tools, when that computer cannot reach Skynet itself (WSL). */
export interface ToolRelayApi {
  open(input: { readonly port?: number }, onEvent: (event: ToolRelayEvent) => void): Promise<ToolRelaySession>;
}

/** A tool server that T3 itself gives to the agents: the user or an agent added it to T3, for every folder or for one. */
export interface EngineMcpServer {
  readonly name: string;
  /** Null: for every folder. */
  readonly folder: string | null;
  /** Its address or its command. Never a secret. */
  readonly address: string;
  readonly on: boolean;
  readonly signIn: "signed_in" | "signed_out" | "none" | "unreachable";
  /** T3 can sign in to it now. */
  readonly canSignIn: boolean;
  /** The folders that switch a general server by themselves. Missing when there are none. */
  readonly folders?: ReadonlyArray<{ readonly folder: string; readonly on: boolean }>;
  /** Its picture as a data URL, when the engine found one. */
  readonly icon?: string;
}

export type EngineMcpServerRef = Pick<EngineMcpServer, "name" | "folder">;

/** An environment variable of a command, or a header of an address. */
export interface EngineMcpValue {
  readonly name: string;
  /** Empty for a saved secret, which never leaves the engine. Empty again keeps it. */
  readonly value: string;
  readonly secret: boolean;
  /** The name of the saved secret. */
  readonly savedAs?: string;
}

export interface EngineMcpSetup {
  readonly kind: "command" | "address";
  readonly command: string;
  readonly args: readonly string[];
  readonly address: string;
  readonly values: readonly EngineMcpValue[];
  /** The user's own registration with the server's sign-in. Null: T3 registers itself. */
  readonly client: { readonly id: string; readonly secret: string; readonly secretSaved: boolean; readonly issuer: string; readonly tokenAddress: string } | null;
}

export interface EngineMcpSave extends EngineMcpServerRef {
  readonly isNew: boolean;
  /** For a new server. An edit keeps the switch. */
  readonly on?: boolean;
  /** `startsWithChat` only when the user changed it: the command starts with each chat, not at its first use. */
  readonly setup: EngineMcpSetup & { readonly startsWithChat?: boolean };
}

export interface FoundMcpServer {
  readonly name: string;
  /** A free name that T3 accepts. */
  readonly newName: string;
  readonly state: "new" | "added" | "unsupported";
  /** False when each CLI has it off. */
  readonly on: boolean;
  /** Settings of the CLI that T3 does not keep. */
  readonly dropped: readonly string[];
  readonly sources: ReadonlyArray<{ readonly cli: string; readonly file: string; readonly folder: string | null }>;
  /** Written secrets are empty: the user types them again. Null when it is not supported. */
  readonly setup: EngineMcpSetup | null;
}

export interface McpApi {
  /** Writes the server as a disabled settings entry; only the chat whose switch is on can use it. Returns its name. */
  register(chatId: string, server: ChatToolServer): Promise<string>;
  /** Removes the entry. Call it only when the chat is deleted. */
  unregister(chatId: string): Promise<void>;
  /** The settings name for a chat, `skynet-<short id>`. */
  serverName(chatId: string): string;
  /** The servers of the CLIs' own configs that did not start. Only Claude, Codex and Copilot report them. */
  failures(): Promise<readonly McpFailure[]>;
  /** Starts the CLI's own sign-in to its server. `url` is the page to open, or null when it is already signed in. */
  signIn(target: McpSignInTarget): Promise<{ readonly url: string | null }>;
  /** Whether the browser finished that sign-in. True also removes the failure. */
  signInFinished(target: McpSignInTarget): Promise<boolean>;
  /** The engine's own tools that the user let Codex always use in a folder. */
  approvals(): Promise<readonly ToolApproval[]>;
  /** Takes these approvals back, so Codex asks again. Returns the approvals that are left. */
  revokeApprovals(approvals: readonly ToolApprovalId[]): Promise<readonly ToolApproval[]>;
  servers(): Promise<readonly EngineMcpServer[]>;
  /** The pictures that the engine found, as data URLs by server name. */
  serverIcons(): Promise<Readonly<Record<string, string>>>;
  setServer(change: EngineMcpServerRef & { readonly on: boolean }): Promise<readonly EngineMcpServer[]>;
  /** Switches a general server for one folder. Null: the folder follows the general switch again. */
  setServerInFolder(change: { readonly name: string; readonly folder: string; readonly on: boolean | null }): Promise<readonly EngineMcpServer[]>;
  startServerSignIn(server: EngineMcpServerRef): Promise<{ readonly url: string }>;
  /** `callbackUrl` is the address that the browser ended on. It holds a code, so nothing logs it. */
  finishServerSignIn(sign: EngineMcpServerRef & { readonly callbackUrl: string }): Promise<void>;
  signOutServer(server: EngineMcpServerRef): Promise<void>;
  /** Signs out, then forgets the server. A sign-out that fails keeps the server. */
  removeServer(server: EngineMcpServerRef): Promise<readonly EngineMcpServer[]>;
  /** What an edit starts with. */
  serverSetup(server: EngineMcpServerRef): Promise<EngineMcpSetup & { readonly startsWithChat: boolean; readonly canSetStart: boolean }>;
  /**
   * Adds a server, or changes one; a new address signs it out first. `invalid` has the reason `<field>:<problem>`, for
   * a value `variable:<problem>:<index>`.
   */
  saveServer(save: EngineMcpSave): Promise<readonly EngineMcpServer[]>;
  /** The servers in the CLIs' own files. T3 asks the site of each address for its icon, so call it only when the user asks. */
  foundServers(): Promise<readonly FoundMcpServer[]>;
  /** The servers in the CLIs' own files that the agents skip, by name. */
  agentServersOff(): Promise<readonly string[]>;
  setAgentServer(name: string, on: boolean): Promise<readonly string[]>;
  /** What the user can do with a server whose sign-in failed at the start of a session, besides the sign-in. */
  signInChoice(name: string): Promise<McpSignInChoice>;
  /** The agents do not ask for the sign-in to this server again. A later sign-in ends this. */
  dismissSignIn(name: string): Promise<void>;
}

/** `turn_off` is `setAgentServer(name, false)`, `off` says that it happened, and `dismiss` is `dismissSignIn`. */
export type McpSignInChoice = "turn_off" | "off" | "dismiss" | "dismissed";

export interface ToolApprovalId {
  readonly project: string;
  readonly account: string;
  readonly server: "t3-code" | "t3-code-direct";
  readonly tool: string;
}

export interface ToolApproval extends ToolApprovalId {
  /** Empty when the engine no longer has the project. */
  readonly folder: string;
  /** Null when the account is gone or has no name. */
  readonly accountName: string | null;
}

/** On or off for each server name. A name that is not here follows the level above. */
export type McpSwitches = Readonly<Record<string, boolean>>;

/** Which of the user's MCP servers a chat and a folder switch on or off: chat over folder over the server's own setting. */
export interface McpScopeApi {
  /** Without a chat, or without a folder, that level is empty. */
  get(of: { readonly chatId?: string; readonly folder?: string }): Promise<{ readonly chat: McpSwitches; readonly folder: McpSwitches }>;
  /** Replaces all switches of the chat. T3 refuses it while the chat works. */
  setChat(chatId: string, switches: McpSwitches): Promise<void>;
  /** Replaces all switches of the folder. */
  setFolder(folder: string, switches: McpSwitches): Promise<void>;
}

/** The CLI signs in inside the session that reported the failure, so the session must still be open. */
export interface McpSignInTarget {
  readonly chatId: string;
  readonly providerThreadId: string;
  readonly server: string;
}

export interface McpFailure {
  readonly account: string;
  readonly driver: string;
  readonly server: string;
  /** Null when a sign-in does not help, or the CLI cannot start one. */
  readonly signIn: McpSignInTarget | null;
}

/** What the organization of this computer does not allow. A missing key allows everything; for a switch, only `false` restricts. */
export interface ManagedPolicyLimits {
  /** The broadest permission mode that a chat may run in. */
  readonly maxRuntimeMode?: PermissionMode;
  readonly telemetry?: boolean;
  readonly webhookTasks?: boolean;
  readonly browserCookieImport?: boolean;
  readonly previewTunnel?: boolean;
  readonly worktreeLayoutCommands?: boolean;
  readonly linkedEnvironments?: boolean;
  readonly mcpGateway?: boolean;
  readonly connect?: boolean;
  /** The kinds of CLI that may run, for example `claudeAgent`. */
  readonly allowedDrivers?: readonly string[];
  /** Per kind of CLI, the account fields that users cannot change; `environment` alone means each variable. */
  readonly lockedInstanceFields?: Readonly<Record<string, readonly string[]>>;
}

/** What the organization of this computer locked. A locked path covers its children, and a parent of a locked path is locked too. */
export interface ManagedPolicySummary {
  readonly organization: string;
  readonly supportUrl?: string;
  readonly lockedSettings: readonly string[];
  /** What the organization chose, for the locked settings that hold one plain value. */
  readonly values: Readonly<Record<string, string | number | boolean | null>>;
  readonly limits: ManagedPolicyLimits;
}

export interface ManagedPolicyApi {
  /** Null on a computer without a policy. */
  get(): Promise<ManagedPolicySummary | null>;
}

export interface StorageApi {
  /** The size of the engine's own database file and the free space inside it; null when the engine does not say it in time. */
  database(): Promise<{
    readonly bytes: number;
    readonly freeBytes: number;
    /** Set when T3 offers to give the free space back. `failed`: the last try did not end well. */
    readonly shrink: { readonly minutes: number; readonly failed: boolean } | null;
  } | null>;
  /** Gives the free space back. The engine is busy for the minutes that `database` tells. */
  shrinkDatabase(): Promise<void>;
  cleanup(): Promise<CleanupRules>;
  changeCleanup(change: Partial<CleanupRules>): Promise<CleanupRules>;
  /** Deletes now by the rules that are on. It cannot be undone, so call it only from the user's own click. */
  runCleanup(): Promise<CleanupReport>;
  /** `null` when no clean-up ran yet. */
  lastCleanup(): Promise<CleanupReport | null>;
}

/** Every rule is off by default. `null` days: off. */
export interface CleanupRules {
  /** Which local files keep a worktree. */
  readonly keepWhen: "any-local-files" | "uncommitted-changes" | "tracked-changes";
  /** Days without work in the worktree. */
  readonly worktreeAfterDays: number | null;
  /** Days after the chat was marked as done. 0: at once. */
  readonly worktreeSettledAfterDays: number | null;
  readonly worktreeOnMerge: boolean;
  readonly worktreeOnDelete: boolean;
  readonly worktreeUnchanged: boolean;
  readonly browserFilesAfterDays: number | null;
  readonly logsAfterDays: number | null;
  /** Deletes the tool calls and the reasoning of chats that are idle for long. The messages stay. */
  readonly oldToolCalls: boolean;
}

export interface CleanupReport {
  readonly automatic: boolean;
  readonly finishedAt: string;
  readonly bytesFreed: number;
  readonly removed: number;
  readonly kept: number;
  readonly failed: number;
  readonly entries: ReadonlyArray<{
    readonly kind: "worktree" | "browser_files" | "logs";
    readonly outcome: "removed" | "kept" | "failed";
    readonly path: string | null;
    readonly chatTitle: string | null;
    readonly bytes: number | null;
  }>;
}

export interface ImportApi {
  /**
   * Old sessions that a CLI already stored on this computer. With `only`, one account that T3 can ask
   * for its list, and one folder; `unsupported` when T3 cannot ask it.
   */
  scan(only?: { readonly folder: string; readonly account: string }): Promise<
    ReadonlyArray<{
      readonly id: string;
      readonly driver: string;
      readonly title: string;
      readonly folder: string;
      /** Empty when the CLI does not say it. */
      readonly updatedAt: string;
      /** Set for a whole folder: T3 imports Claude, Codex and Pi sessions by folder, not one by one. */
      readonly chats?: number;
      /** Set for a whole folder: whether it is in a Git repository. */
      readonly git?: boolean;
      /** Set for a whole folder: whether the engine already has a project for it. */
      readonly known?: boolean;
      /** The agent can delete this session, and no chat uses it. */
      readonly canDelete?: true;
      /** This account could not list its sessions, so the entry cannot be imported. */
      readonly error?: string;
    }>
  >;
  /** Takes ids of the last `scan`. A folder gives one result for each new chat, all with the same `sessionId`. */
  import(sessionIds: readonly string[]): Promise<ReadonlyArray<{ readonly sessionId: string; readonly chatId: string | null; readonly error: string | null }>>;
  /** Deletes a session with `canDelete` of the last `scan`, in the store of its agent. It cannot be undone. */
  delete(sessionId: string): Promise<void>;
  /** The CLIs' own ids of the sessions that the chats of a folder use, so no list offers them again. */
  used(folder: string): Promise<readonly string[]>;
}

export interface ChangesApi {
  /**
   * The patches of some turns. `from: 0` is the start of the chat.
   * The first is the chat's folder (`folder: ""`), then each repository below it that changed; its paths start at `folder`.
   */
  turns(
    chatId: string,
    input: { readonly from: number; readonly to: number; readonly ignoreWhitespace?: boolean },
  ): Promise<ReadonlyArray<{ readonly folder: string; readonly patch: string }>>;
  /** The repositories below the chat's folder, submodules too, as relative paths. The two calls below take one as `repository`. */
  repositories(chatId: string): Promise<readonly string[]>;
  /** `working-tree`: not committed. `branch`: all work since the base. `truncated`: the patch is not complete.
   * `commit`: the commit on the old side, null before the first commit and for `commit`. */
  preview(
    chatId: string,
    input: { readonly source: "working-tree" | "branch" | "commit"; readonly baseRef?: string; readonly commitSha?: string; readonly ignoreWhitespace?: boolean; readonly repository?: string },
  ): Promise<{ readonly patch: string; readonly truncated: boolean; readonly baseRef: string | null; readonly headRef: string | null; readonly commit: string | null }>;
  /** The complete text of a changed file on both sides. `baseRef` and `headRef` come from `preview`. Never of an environment file. */
  fileContents(
    chatId: string,
    input: { readonly source: "working-tree" | "branch" | "commit"; readonly change: "edited" | "added" | "removed" | "renamed"; readonly baseRef: string | null; readonly headRef: string | null; readonly oldPath: string; readonly path: string; readonly repository?: string },
  ): Promise<{ readonly before: string; readonly after: string }>;
  commits(chatId: string, baseRef?: string, repository?: string): Promise<{ readonly commits: ReadonlyArray<{ readonly sha: string; readonly subject: string; readonly committedAt: string }>; readonly truncated: boolean }>;
}

export interface GitStatus {
  readonly isRepository: boolean;
  readonly hasRemote: boolean;
  /** Null on a commit without a branch. */
  readonly branch: string | null;
  readonly isDefaultBranch: boolean;
  readonly files: ReadonlyArray<{ readonly path: string; readonly added: number; readonly removed: number }>;
  /** Null until T3 read it, or without a remote. */
  readonly remote: {
    readonly hasUpstream: boolean;
    readonly ahead: number;
    readonly behind: number;
    readonly aheadOfDefault: number | null;
    readonly pullRequest: { readonly number: number; readonly title: string; readonly url: string; readonly state: "open" | "closed" | "merged"; readonly isDraft: boolean } | null;
  } | null;
}

/** One repository of the chat's folder. The folder itself has an empty path. */
export interface RepositoryGitStatus {
  readonly path: string;
  /** The name of its folder. */
  readonly name: string;
  /** The repository around it records which commit of it to use. */
  readonly submodule: boolean;
  readonly status: GitStatus;
}

export type GitAction = "commit" | "push" | "create_pr" | "commit_push" | "commit_push_pr";

export type GitRunEvent =
  | { readonly type: "phase"; readonly phase: "branch" | "commit" | "push" | "pr" }
  /** Text of a Git hook. */
  | { readonly type: "output"; readonly text: string }
  /** Last event. `phase` says what failed: a commit before it stays. */
  | { readonly type: "failed"; readonly phase: string | null; readonly message: string }
  /** Last event. `commit` is null when there was nothing to commit. */
  | {
      readonly type: "done";
      readonly branch: string | null;
      readonly commit: string | null;
      readonly pushed: boolean;
      readonly pullRequest: { readonly url: string; readonly number: number | null; readonly created: boolean } | null;
    };

export interface GitApi {
  /** `repository`: a path that `changes.repositories` gives. Without it, the chat's folder. */
  watchStatus(chatId: string, onChange: (status: GitStatus) => void, onError: (error: LocalChatError) => void, repository?: string): Unsubscribe;
  /** The chat's folder first, then each repository below it. One stream for all of them: a browser has few connections. */
  watchRepositories(chatId: string, onChange: (repositories: readonly RepositoryGitStatus[]) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /**
   * Runs one time, never again after a lost connection. Without `message`, T3 lets a CLI write it.
   * `repository` is as for `watchStatus`. `newBranch` makes a branch first. With `expectedBranch`, T3 refuses when the folder moved to another branch.
   */
  run(
    input: { readonly chatId: string; readonly repository?: string; readonly action: GitAction; readonly message?: string; readonly newBranch?: boolean; readonly expectedBranch?: string; readonly files?: readonly string[] },
    onEvent: (event: GitRunEvent) => void,
  ): Promise<GitRunSession>;
  /** Makes the branch and moves the folder to it. T3 refuses while a turn runs there. */
  createBranch(chatId: string, name: string): Promise<void>;
  switchBranch(chatId: string, name: string): Promise<string | null>;
  /** False when there was nothing new. */
  pull(chatId: string, repository?: string): Promise<boolean>;
  init(chatId: string): Promise<void>;
  /** The branch alone, for a folder that has no chat yet. Much cheaper than `watchStatus`. */
  watchBranch(folder: string, onChange: (branch: FolderBranch) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** T3 reads the branch again. A switch outside T3 can stay unseen until then. */
  refreshBranch(folder: string): Promise<void>;
}

export interface FolderBranch {
  readonly isRepository: boolean;
  /** Null without a repository, and on a commit that is no branch. */
  readonly name: string | null;
}

export interface GitRunSession {
  /** Stops watching. The action goes on. */
  detach(): void;
}

export interface LinkedPullRequest {
  readonly repository: string;
  readonly number: number;
  readonly url: string;
  /** Null until T3 read it from the host. */
  readonly title: string | null;
  readonly state: "open" | "closed" | "merged" | null;
  readonly isDraft: boolean;
  readonly branch: string | null;
  /** Only for an open pull request. */
  readonly checks: "passing" | "failing" | "pending" | null;
  readonly review: "approved" | "changes-requested" | "review-required" | null;
  readonly author: string | null;
  readonly additions: number | null;
  readonly deletions: number | null;
  /** The pull request that the chat works on now. One link at most has it. */
  readonly current: boolean;
  /** Lowest first in the orders "blocked" and "ready to merge" of T3. */
  readonly blockedRank: number;
  readonly readyRank: number;
  /** The same for each pull request of one stack. */
  readonly stack: string;
  /** The layers below this one that the chat links too. */
  readonly depth: number;
  /** On the first layer of a stack: how many layers the chat links. */
  readonly stackSize: number | null;
  /** T3 tells the CLI in this chat about failed checks, conflicts and reviews. */
  readonly watching: boolean;
}

export interface PullRequestsApi {
  watchLinks(chatId: string, onChange: (links: readonly LinkedPullRequest[]) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** Takes the full address of the pull request. */
  link(chatId: string, url: string): Promise<void>;
  unlink(chatId: string, url: string): Promise<void>;
  setWatching(chatId: string, url: string, watching: boolean): Promise<void>;
  /** Asks the host. `reference` is a number or an address. */
  resolve(folder: string, reference: string): Promise<{ readonly number: number; readonly title: string; readonly url: string; readonly baseBranch: string; readonly headBranch: string; readonly state: "open" | "closed" | "merged" }>;
  /** Gets the branch of a pull request. Start the chat there with `Workspace`. Not `onHead`: the branch has other commits than the pull request. */
  prepare(input: { readonly folder: string; readonly reference: string; readonly workspace: "folder" | "new-worktree" }): Promise<{ readonly branch: string; readonly worktreePath: string | null; readonly onHead: boolean }>;
}

export interface PullGlance {
  readonly repository: string;
  readonly number: number;
  readonly title: string;
  readonly state: "open" | "draft" | "closed" | "merged";
  readonly author: string;
  readonly createdAt: string;
  /** The comment or the commit that the link names. Null for a link to the pull request itself. */
  readonly subject:
    | { readonly kind: "comment"; readonly author: string; readonly createdAt: string; readonly review: string | null; readonly text: string }
    | { readonly kind: "commit"; readonly oid: string; readonly title: string; readonly author: string | null; readonly createdAt: string }
    | null;
}

/** What a pull request is, without its talk and its checks. */
export interface PullSummary {
  readonly repository: string;
  readonly number: number;
  readonly title: string;
  readonly state: "open" | "draft" | "closed" | "merged";
}

/** Names one pull request in each call. `project` is the id that a list or `locate` gives. */
export interface PullAddress {
  readonly project: string;
  readonly host: string;
  readonly repository: string;
  readonly number: number;
}

export interface HostedPull extends PullAddress {
  /** The folder of the project that reads this pull request. */
  readonly folder: string;
  readonly title: string;
  readonly url: string;
  readonly author: string;
  readonly state: "open" | "closed" | "merged";
  readonly isDraft: boolean;
  readonly headBranch: string;
  readonly baseBranch: string;
  readonly additions: number;
  readonly deletions: number;
  readonly updatedAt: string;
  readonly mine: boolean;
  readonly reviewRequested: boolean;
  readonly review: "approved" | "changes-requested" | "review-required" | "none";
  readonly checks: "passing" | "failing" | "pending" | "none";
  readonly mergeability: "mergeable" | "conflicting" | "unknown";
  readonly labels: ReadonlyArray<{ readonly name: string; readonly color: string | null }>;
  /** The place in a stack that the host knows. Position 1 merges first. Always null in `get`: `stack` gives it. */
  readonly stack: { readonly number: number; readonly position: number; readonly size: number } | null;
}

export type PullVerdict = "comment" | "approve" | "request-changes";
export type PullMergeMethod = "merge" | "squash" | "rebase" | "fast-forward";
export type PullHostAction = "ready" | "draft" | "close" | "reopen" | "delete-branch" | "update-branch" | "enable-auto-merge" | "disable-auto-merge" | "revert" | "approve-workflows";

export interface PullRemark {
  readonly id: string;
  readonly author: string;
  readonly body: string;
  readonly createdAt: string;
  /** The address of this comment on the host. */
  readonly url: string | null;
  /** The review that a line comment came with. A review with no text has no item of its own. */
  readonly reviewUrl?: string;
  /** Null: the host takes no reactions here. */
  readonly reactions: readonly IssueReaction[] | null;
  /** Give this back with `editComment`. Null: this account cannot change the text. */
  readonly editAs: "issue-comment" | "review-comment" | null;
}

/** Layer 1 merges first. `head` is null when the host did not send the commit; such a stack cannot merge. */
export interface PullStack {
  readonly number: number;
  readonly url: string;
  readonly base: string;
  readonly layers: ReadonlyArray<{ readonly number: number; readonly title: string; readonly isDraft: boolean; readonly headBranch: string; readonly state: "open" | "closed" | "merged"; readonly head: string | null }>;
}

export interface PullReviewerChoice {
  readonly id: string;
  readonly kind: "user" | "team";
  readonly name: string;
  readonly requested: boolean;
}

export interface PullArtifact {
  readonly number: number;
  readonly name: string;
  readonly author: string | null;
  readonly markdown: string | null;
  /** The version of the HTML text. Null: the file has no HTML. */
  readonly htmlAt: string | null;
}

export type PullTimelineItem =
  | (PullRemark & { readonly kind: "comment" })
  | (PullRemark & { readonly kind: "review"; readonly verdict: PullVerdict })
  | { readonly kind: "commit"; readonly id: string; readonly author: string; readonly title: string; readonly createdAt: string }
  | { readonly kind: "thread"; readonly id: string; readonly createdAt: string; readonly path: string; readonly line: number | null; readonly resolved: boolean; readonly comments: readonly PullRemark[] };

export interface PullReview {
  /** The host tells only the list whose review it waits for. */
  readonly pull: Omit<HostedPull, "reviewRequested">;
  readonly body: string;
  /** The reactions on the pull request itself. Null: the host has none. */
  readonly reactions: readonly IssueReaction[] | null;
  /** The people and teams that the host asked for a review. */
  readonly reviewers: readonly string[];
  /** What the host and the rights of the account allow, apart from `actions`. */
  readonly can: { readonly edit: boolean; readonly labels: boolean; readonly reviewers: boolean; readonly searchReviewers: boolean; readonly artifacts: boolean; readonly stack: boolean; readonly mergeStack: boolean; readonly rebaseStack: boolean; readonly autoMergeStack: boolean };
  /** The place in the merge queue. */
  readonly queue: { readonly state: "queued" | "awaiting-checks" | "mergeable" | "unmergeable" | "locked"; readonly position: number } | null;
  /** Why the host took it out of the queue. */
  readonly queueRemoval: { readonly at: string; readonly reason: string | null } | null;
  /** The commit that this answer shows. Give it back with a merge. */
  readonly head: string | null;
  readonly checks: ReadonlyArray<{ readonly name: string; readonly status: "pending" | "action-required" | "success" | "failure" | "skipped" | "neutral" | "cancelled"; readonly description: string | null; readonly url: string | null }>;
  /** Oldest first. */
  readonly events: readonly PullTimelineItem[];
  readonly behindBy: number;
  readonly autoMerge: boolean;
  /** What the host, the rights of the account and the state of the pull request allow now. The default of the settings is first. */
  readonly mergeMethods: readonly PullMergeMethod[];
  readonly actions: readonly PullHostAction[];
  readonly verdicts: readonly PullVerdict[];
  readonly canMerge: boolean;
  readonly patch: string;
  /** The end of the patch is missing. */
  readonly patchCut: boolean;
  /** Changed files that the patch leaves out. */
  readonly omitted: ReadonlyArray<{ readonly path: string; readonly additions: number; readonly deletions: number }>;
  /** `omittedPatch` can read the files of `omitted`. */
  readonly omittedReadable: boolean;
  /** The host did not send the patch. The other fields are complete. */
  readonly patchMissing: boolean;
  /** `changed`: the file got new commits after the user marked it. A file that is not here is not viewed. */
  readonly viewed: Readonly<Record<string, "yes" | "changed">>;
}

/** A comment on lines of the diff. `side` is `old` for a removed line, and `oldLine`/`newLine` are what the diff shows for the last line. */
export interface PullLineComment {
  readonly path: string;
  readonly body: string;
  readonly kind: "added" | "deleted" | "context";
  readonly oldLine?: number;
  readonly newLine?: number;
  /** The first line of a range, with the same fields. */
  readonly start?: { readonly kind: "added" | "deleted" | "context"; readonly oldLine?: number; readonly newLine?: number };
}

export type PullChange = "edited" | "added" | "removed" | "renamed";

/** Counts of changed lines. Null: the host does not give the lines of all files. */
export interface PullBreakdown {
  readonly code: { readonly additions: number; readonly deletions: number };
  readonly tests: { readonly additions: number; readonly deletions: number };
  readonly mocks: { readonly additions: number; readonly deletions: number };
  readonly generated: { readonly additions: number; readonly deletions: number };
  readonly docs: { readonly additions: number; readonly deletions: number };
}

export interface PullChecks {
  readonly state: HostedPull["state"];
  /** One word for all of them. */
  readonly result: HostedPull["checks"];
  readonly checks: PullReview["checks"];
}

export interface PullReviewsApi {
  /** `failures`: projects that T3 could not read. The other pulls are complete. */
  list(): Promise<{ readonly pulls: readonly HostedPull[]; readonly failures: ReadonlyArray<{ readonly where: string; readonly reason: string }> }>;
  /** Finds the project that reads the pull request at this address. With a chat, it is the project of the chat. */
  locate(url: string, chatId?: string): Promise<PullAddress & { readonly folder: string }>;
  /** What a card over a link to a pull request shows. */
  glance(url: string, chatId?: string): Promise<PullGlance>;
  /** Cheaper than `glance`: T3 asks the host only for the summary. */
  summary(url: string, chatId?: string): Promise<PullSummary>;
  /** `fresh` asks the host again. Without it, T3 can answer from its memory. */
  get(pull: PullAddress, fresh?: boolean): Promise<PullReview>;
  /** The state and the checks now, much cheaper than `get`. Null: the host cannot give them alone. */
  checks(pull: PullAddress): Promise<PullChecks | null>;
  /** Calls `onChange` when T3 saw a change on the host. `null` means: any pull request. */
  watch(onChange: (change: { readonly repository: string | null; readonly number: number | null }) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** Refuses when `head` is no longer the last commit. */
  merge(pull: PullAddress, input: { readonly method: PullMergeMethod; readonly head: string | null }): Promise<void>;
  run(pull: PullAddress, input: { readonly action: PullHostAction; readonly head: string | null }): Promise<void>;
  comment(pull: PullAddress, body: string): Promise<void>;
  reply(pull: PullAddress, thread: string, body: string): Promise<void>;
  setResolved(pull: PullAddress, thread: string, resolved: boolean): Promise<void>;
  setViewed(pull: PullAddress, path: string, viewed: boolean): Promise<void>;
  submitReview(pull: PullAddress, input: { readonly verdict: PullVerdict; readonly body: string; readonly head: string | null; readonly comments: readonly PullLineComment[] }): Promise<void>;
  /** Without `comment`: a reaction on the pull request itself. */
  react(pull: PullAddress, input: { readonly comment?: string; readonly content: IssueReactionContent; readonly on: boolean }): Promise<void>;
  edit(pull: PullAddress, change: { readonly title?: string; readonly body?: string }): Promise<void>;
  editComment(pull: PullAddress, comment: { readonly id: string; readonly as: "issue-comment" | "review-comment" }, body: string): Promise<void>;
  /** All labels of the repository. `more`: the host has more than this list. */
  labels(pull: PullAddress): Promise<{ readonly labels: ReadonlyArray<{ readonly name: string; readonly color: string | null; readonly applied: boolean }>; readonly more: boolean }>;
  setLabel(pull: PullAddress, name: string, on: boolean): Promise<void>;
  /** `query` asks the host for people after the first page. */
  reviewers(pull: PullAddress, query?: string): Promise<{ readonly reviewers: readonly PullReviewerChoice[]; readonly more: boolean }>;
  requestReviewer(pull: PullAddress, reviewer: { readonly id: string; readonly kind: "user" | "team" }, on: boolean): Promise<void>;
  /** Null when the pull request is in no stack. */
  stack(pull: PullAddress): Promise<PullStack | null>;
  /** `merge` and `enable-auto-merge` land the layers up to this pull request. `rebase` changes all open layers. The host refuses when a layer is no longer as in `stack`. */
  runStack(pull: PullAddress, input: { readonly action: "merge" | "enable-auto-merge" | "disable-auto-merge" | "rebase"; readonly stack: Pick<PullStack, "number" | "layers">; readonly method?: PullMergeMethod }): Promise<void>;
  /** Files that an agent added to one commit. With `html` it also reads the HTML text of that file. */
  artifacts(pull: PullAddress, input: { readonly page: number; readonly head: string | null; readonly html?: { readonly number: number; readonly at: string } }): Promise<{ readonly items: readonly PullArtifact[]; readonly more: boolean; readonly html: { readonly source: string; readonly preview: string } | null }>;
  /** Labels or authors of the repositories of all projects, for the filter of the list. `query` asks the hosts for names after the first page. */
  filterOptions(input: { readonly kind: "labels" | "authors"; readonly query?: string }): Promise<{ readonly labels: ReadonlyArray<{ readonly name: string; readonly color: string | null }>; readonly authors: readonly string[]; readonly more: boolean }>;
  /** The changed lines by the type of the file. */
  breakdown(pull: PullAddress): Promise<PullBreakdown | null>;
  /** The chats that work on this pull request. */
  chats(pull: PullAddress): Promise<ReadonlyArray<{ readonly id: string; readonly title: string; readonly archived: boolean }>>;
  /** The patch of one file of `omitted`. */
  omittedPatch(pull: PullAddress, path: string): Promise<{ readonly patch: string; readonly patchCut: boolean }>;
  /** The change of one commit. `sha` is the complete id. */
  commitPatch(pull: PullAddress, sha: string): Promise<Pick<PullReview, "patch" | "patchCut" | "omitted">>;
  /** The complete text of a changed file on both sides. Never of an environment file. */
  fileContents(pull: PullAddress, file: { readonly change: PullChange; readonly oldPath: string; readonly path: string }): Promise<{ readonly before: string; readonly after: string }>;
}

export interface ReviewGuideStop {
  readonly title: string;
  readonly summary: string;
  readonly attention: { readonly kind: "tradeoff" | "contract" | "product" | "risk" | "accessibility"; readonly note: string } | null;
  readonly excerpts: ReadonlyArray<{ readonly path: string; readonly side: "new" | "old"; readonly start: number; readonly end: number; readonly caption: string | null }>;
  readonly files: ReadonlyArray<{ readonly path: string; readonly note: string | null }>;
  readonly notes: ReadonlyArray<{ readonly path: string; readonly line: number; readonly title: string; readonly body: string }>;
  readonly questions: readonly string[];
}

export interface ReviewGuideState {
  readonly guide: { readonly head: string; readonly writtenAt: string; readonly model: ModelChoice; readonly stops: readonly ReviewGuideStop[] } | null;
  readonly run: { readonly status: "running"; readonly head: string; readonly startedAt: string } | { readonly status: "failed"; readonly head: string; readonly detail: string } | null;
  /** The last commit of the pull request. */
  readonly head: string | null;
}

export interface ReviewGuideSettings {
  readonly enabled: boolean;
  /** Null: the model that writes the other texts. */
  readonly model: ModelChoice | null;
  readonly instructions: string;
}

export interface ReviewGuidesApi {
  get(pull: PullAddress): Promise<ReviewGuideState>;
  /** Starts the work and returns. T3 reads the pull request in a temporary copy and deletes the copy after. */
  write(pull: PullAddress): Promise<void>;
  settings(): Promise<ReviewGuideSettings>;
  changeSettings(change: Partial<ReviewGuideSettings>): Promise<ReviewGuideSettings>;
}

/** A service that keeps repositories, or a tool that manages versions. */
export interface SourceControlTool {
  readonly kind: string;
  readonly label: string;
  /** The program of this tool is on this computer, or it needs none. */
  readonly available: boolean;
  readonly version: string | null;
}

/** The account of one owner or of one repository "owner/name", in place of the account of the host. */
export interface AccountRule {
  readonly kind: "owner" | "repository";
  readonly name: string;
  readonly account: string;
}

/** The accounts of one host of a service, and how the app uses them. */
export interface HostAccounts {
  readonly host: string;
  /** False: the app does not use this host. */
  readonly on: boolean;
  /** The choice of the user; null follows the program of the service. It can be an account that is signed out now. */
  readonly account: string | null;
  /** The accounts that work. */
  readonly accounts: readonly string[];
  /** The accounts that need a new sign-in. */
  readonly broken: readonly string[];
  /** The name of the environment variable that replaces the choice. */
  readonly variable: string | null;
  /** Null: this host has no rules, or only one account. */
  readonly rules: readonly AccountRule[] | null;
  /** The owners and repositories of the projects that have no rule, each with the account that a new rule starts with. */
  readonly newRules: readonly AccountRule[];
}

/** One detail that a person saves to sign in to a service. A stored secret never comes back. */
export interface HostLoginField {
  /** A host address when the service keeps one token for each host; else the name of the field. */
  readonly key: string;
  readonly secret: boolean;
  /** Something is saved. */
  readonly saved: boolean;
  /** The text of a field that is no secret. */
  readonly text: string | null;
  /** The secret stays in a source, and this is its place. */
  readonly reference: SecretReference | null;
}

/** How a person signs in to a service inside the app. */
export interface HostLogin {
  readonly fields: readonly HostLoginField[];
  /** Null: the service has fixed fields. Else a new token can be saved for any host. */
  readonly perHost: {
    readonly defaultHost: string;
    /** The environment variable and the program that a saved token replaces. */
    readonly variable: string;
    readonly program: string;
    /** The page that makes a token; `{host}` is the place of the host. */
    readonly newTokenUrl: string;
  } | null;
  /** The sign-in with a code through an app of the service. Null: no app is set on this computer. */
  readonly app: { readonly host: string; readonly signedIn: boolean } | null;
}

export type AppSignInFailure = "not-started" | "cancelled" | "denied" | "expired" | "failed";
export type AppSignInState = { readonly status: "waiting" | "done" } | { readonly status: "failed"; readonly reason: AppSignInFailure };

export interface SourceControlHost extends SourceControlTool {
  /** Null: only the program of the service can sign in. */
  readonly login: HostLogin | null;
  readonly signedIn: boolean | null;
  /** One entry for each account that the program of this service knows. */
  readonly accounts: ReadonlyArray<{ readonly host: string; readonly account: string; readonly active: boolean }>;
  /** The app offers this service for a new repository. */
  readonly offered: boolean;
  /** Each host whose accounts the user can choose. */
  readonly choices: readonly HostAccounts[];
}

export interface SourceControlApi {
  /** Asks the programs again on each call. It never gives a token. */
  discover(): Promise<{ readonly tools: readonly SourceControlTool[]; readonly hosts: readonly SourceControlHost[] }>;
  /** The address where `publish` makes the repository. Null: the service does not say it. */
  publishHost(chatId: string, kind: string, repository?: string): Promise<string | null>;
  /**
   * Makes an empty repository on the service, adds it as the remote and pushes the branch. `name` is "owner/name".
   * Refuses when the service would now use a host other than `host`. `pushed` is false when there is no commit to push.
   */
  publish(chatId: string, input: { readonly kind: string; readonly name: string; readonly visibility: "private" | "public"; readonly host: string | null; readonly repository?: string }): Promise<{ readonly url: string; readonly branch: string; readonly remote: string; readonly pushed: boolean }>;
  /** `own` is the choice of the project. Null: no choice; T3 then takes the first method that the host allows. */
  mergeMethod(project?: string): Promise<{ readonly general: PullMergeMethod | null; readonly own: PullMergeMethod | null }>;
  setMergeMethod(input: { readonly project?: string; readonly method: PullMergeMethod | null }): Promise<void>;
  setOffered(input: { readonly kind: string; readonly on: boolean }): Promise<void>;
  /** For the host, or for one owner or repository of it. Null follows the program of the service again, or removes the rule. */
  setAccount(input: { readonly kind: string; readonly host: string; readonly account: string | null; readonly rule?: Pick<AccountRule, "kind" | "name"> }): Promise<void>;
  setHostOn(input: { readonly kind: string; readonly host: string; readonly on: boolean }): Promise<void>;
  /** `field` is the `key` of a login field. Null removes what is saved. */
  saveLogin(input: { readonly kind: string; readonly field: string; readonly value: string | SecretReference | null }): Promise<void>;
  /** Asks the service for a code. The person types it at `url`. */
  startAppSignIn(input: { readonly kind: string; readonly host: string }): Promise<{ readonly code: string; readonly url: string; readonly expiresAt: number }>;
  /** The state of the last `startAppSignIn` of this host. It answers at once. */
  appSignInState(input: { readonly kind: string; readonly host: string }): Promise<AppSignInState>;
  cancelAppSignIn(input: { readonly kind: string; readonly host: string }): Promise<void>;
  /** Forgets the sign-in on this computer. The service can still list the app until the person removes it there. */
  appSignOut(input: { readonly kind: string; readonly host: string }): Promise<void>;
  /** If the signed-in app can read a repository "owner/name". */
  appAccess(input: { readonly kind: string; readonly host: string; readonly repository: string }): Promise<"covered" | "not-covered" | "signed-out">;
  /** If the GitHub account of this computer gave the repository of Skynet a star. False also when the service did not answer. */
  starred(): Promise<boolean>;
  /** Only after a click of the person. False: the account cannot give a star. */
  star(): Promise<boolean>;
}

export interface IssueState {
  readonly id: string;
  /** The own name of a tracker. Empty when `category` and `reason` say it all, as on GitHub. */
  readonly name: string;
  readonly category: "open" | "closed";
  readonly reason: "completed" | "not-planned" | null;
}

export interface IssueSummary {
  /** Names the issue in each call. Do not read it. */
  readonly id: string;
  /** "#41" or "ACME-41". */
  readonly key: string;
  readonly repository: string;
  readonly title: string;
  readonly url: string;
  readonly author: string;
  readonly state: IssueState;
  readonly createdAt: string;
  readonly updatedAt: string;
  readonly assignees: readonly string[];
  readonly labels: ReadonlyArray<{ readonly name: string; readonly color: string }>;
  readonly comments: number;
}

export type IssueReactionContent = "thumbs-up" | "thumbs-down" | "laugh" | "hooray" | "confused" | "heart" | "rocket" | "eyes";

export interface IssueReaction {
  readonly content: IssueReactionContent;
  readonly count: number;
  /** Some of the other people who reacted. It never names this account. */
  readonly people: readonly string[];
  readonly mine: boolean;
}

export type IssueEvent = { readonly id: string; readonly author: string; readonly createdAt: string } & (
  /** `reactions` is null when the tracker has none. */
  | { readonly kind: "comment"; readonly body: string; readonly reactions: readonly IssueReaction[] | null }
  | { readonly kind: "closed" | "reopened" | "labeled" | "unlabeled" | "assigned" | "unassigned" | "renamed" | "referenced" | "moved"; readonly what: string }
);

export interface IssueDetail {
  readonly issue: IssueSummary;
  /** The folder of the project that reads this issue. */
  readonly folder: string;
  readonly body: string;
  /** What this account can change. An empty list means read only. */
  readonly can: ReadonlyArray<"edit" | "comment" | "state" | "labels" | "assignees" | "react">;
  /** Null when the tracker has no reactions. */
  readonly reactions: readonly IssueReaction[] | null;
  readonly states: readonly IssueState[];
  readonly events: readonly IssueEvent[];
  readonly olderCursor: string | null;
  readonly commentsFailed: boolean;
  /** The id is the address of the pull request. */
  readonly pulls: ReadonlyArray<{ readonly id: string; readonly repository: string; readonly number: number; readonly title: string; readonly state: "open" | "closed" | "merged"; readonly closes: boolean }>;
  readonly chats: ReadonlyArray<{ readonly id: string; readonly title: string }>;
}

export interface IssueQuery {
  readonly scope: "everyone" | "assigned" | "opened" | "mentions";
  readonly state: "open" | "closed" | "all";
  readonly sort: "updated" | "newest";
  /** The id of a place that a page gives. */
  readonly repository?: string;
  readonly query?: string;
  /** From the page before, with the same other fields. */
  readonly cursors?: Readonly<Record<string, string>>;
  /** Asks the tracker again. Without it, T3 can answer from its memory. */
  readonly refresh?: boolean;
}

export interface IssuePage {
  readonly issues: readonly IssueSummary[];
  readonly places: ReadonlyArray<{ readonly id: string; readonly name: string; readonly host: string; readonly canCreate: boolean }>;
  /** Null on the last page. */
  readonly cursors: Readonly<Record<string, string>> | null;
  /** How many projects and trackers did not answer. */
  readonly failed: number;
}

export interface LinkedIssue {
  readonly id: string;
  readonly key: string;
  readonly title: string;
  readonly url: string;
}

/** Issues of GitHub, Linear and the other trackers of T3. The filters and the search run on the tracker. */
export interface IssueTemplates {
  readonly templates: ReadonlyArray<{
    readonly key: string;
    readonly name: string;
    readonly about: string;
    readonly title: string;
    readonly body: string;
    readonly labels: readonly string[];
    readonly assignees: readonly string[];
  }>;
  /** Forms that open only on the site of the tracker. */
  readonly links: ReadonlyArray<{ readonly name: string; readonly about: string; readonly url: string }>;
  /** False when the repository takes no issue without a template. */
  readonly blank: boolean;
}

export interface IssuesApi {
  list(query: IssueQuery): Promise<IssuePage>;
  get(issue: string, refresh?: boolean): Promise<IssueDetail>;
  olderComments(issue: string, cursor: string): Promise<{ readonly events: readonly IssueEvent[]; readonly olderCursor: string | null }>;
  /** What the repository offers for labels and people. */
  choices(issue: string): Promise<{ readonly labels: IssueSummary["labels"]; readonly people: readonly string[] }>;
  /** `repository` is the id of a place. Gives the id of the new issue. */
  create(input: { readonly repository: string; readonly title: string; readonly body: string; readonly labels?: readonly string[]; readonly assignees?: readonly string[] }): Promise<string>;
  /** `repository` is the id of a place. A tracker without templates gives none. */
  templates(repository: string): Promise<IssueTemplates>;
  /** Without a `comment` it is a reaction to the issue itself. */
  react(issue: string, reaction: { readonly comment?: string; readonly content: IssueReactionContent; readonly on: boolean }): Promise<void>;
  edit(issue: string, change: { readonly title: string; readonly body: string }): Promise<void>;
  comment(issue: string, body: string): Promise<void>;
  /** `state` is the id of one of the states of the issue. */
  setState(issue: string, state: string): Promise<void>;
  setLabels(issue: string, labels: readonly string[]): Promise<void>;
  setAssignees(issue: string, people: readonly string[]): Promise<void>;
  /** The states of linked issues now. It leaves out what the tracker does not give. */
  states(issues: readonly string[]): Promise<ReadonlyArray<{ readonly id: string; readonly state: IssueState }>>;
  watchLinks(chatId: string, onChange: (links: readonly LinkedIssue[]) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  link(chatId: string, issue: string): Promise<void>;
  unlink(chatId: string, issue: string): Promise<void>;
}

/** One account of a tracker that is not a Git host. The key itself never comes back. */
export interface IssueTrackerAccount {
  readonly tracker: string;
  /** Null for the first account of the tracker. */
  readonly accountId: string | null;
  readonly name: string;
  /** The page of the tracker that makes a key. */
  readonly keyUrl: string | null;
  /** What the tracker needs beside the key, for example the site. None of it is secret. */
  readonly fields: ReadonlyArray<{ readonly key: string; readonly example: string; readonly value: string }>;
  /** A key is stored. */
  readonly connected: boolean;
  /** Who the key signs in as. Null with a stored key means that the tracker refuses it. */
  readonly person: string | null;
  /** The teams or projects that a folder can take its issues from. */
  readonly scopes: ReadonlyArray<{ readonly key: string; readonly name: string }>;
}

export interface IssueTrackerFolder {
  readonly id: string;
  readonly path: string;
  /** The first scope takes the new issues of agents. Null when the folder has none. */
  readonly bound: { readonly tracker: string; readonly accountId: string | null; readonly scopes: readonly string[] } | null;
}

/** An error of `connect` has the reason "rejected" (the tracker refuses the key), "duplicate" or "failed". */
export interface IssueTrackersApi {
  list(): Promise<{ readonly accounts: readonly IssueTrackerAccount[]; readonly folders: readonly IssueTrackerFolder[] }>;
  /** T3 asks the tracker first and stores only a key that works. `add` makes one more account. */
  connect(input: { readonly tracker: string; readonly accountId?: string; readonly add?: boolean; readonly key: string; readonly fields?: Readonly<Record<string, string>> }): Promise<void>;
  /** Removes the stored key and frees the folders of this account. */
  disconnect(account: { readonly tracker: string; readonly accountId?: string }): Promise<void>;
  /** Scopes that the folder has already keep their order. No scope frees the folder. */
  bind(input: { readonly folder: string; readonly tracker: string; readonly accountId?: string; readonly scopes: readonly string[] }): Promise<void>;
}

export interface FileEntries {
  readonly entries: ReadonlyArray<{ readonly path: string; readonly kind: "file" | "directory"; readonly ignored?: true }>;
  readonly truncated: boolean;
}

/** Paths are relative to the chat's folder. */
export interface FilesApi {
  /** The folders in a folder of this computer. An empty path is the home folder. Only a paired browser uses it: the desktop app has its own dialog. */
  browse(path: string): Promise<FolderLevel>;
  /** One level with `directory`, all files without it. An empty `directory` is the chat's folder. Only one level has what Git ignores. */
  list(chatId: string, directory?: string): Promise<FileEntries>;
  find(chatId: string, query: string): Promise<FileEntries>;
  /** The file that a link in a reply means, when no file is at the path as written: in the chat's folder, else in another project. Null: open the path as written. */
  locate(chatId: string, path: string): Promise<{ readonly folder: string; readonly path: string } | null>;
  /** The files that Git ignores with `query` in the path. T3 leaves out a folder that is ignored as a whole. */
  listIgnored(chatId: string, query: string): Promise<{ readonly paths: readonly string[]; readonly truncated: boolean }>;
  /** `regexError`: the pattern is wrong, so T3 searched for the plain text. */
  searchText(chatId: string, input: { readonly query: string; readonly caseSensitive?: boolean; readonly wholeWord?: boolean; readonly regex?: boolean }): Promise<{
    readonly matches: ReadonlyArray<{ readonly path: string; readonly line: number; readonly text: string; readonly ranges: ReadonlyArray<{ readonly start: number; readonly end: number }> }>;
    readonly truncated: boolean;
    readonly regexError: string | null;
  }>;
  /** Text only: a file without text throws with the reason `binary_file`. `revision` is null when the file cannot be saved: it is cut, or T3 refuses writes to it. */
  read(chatId: string, path: string): Promise<{ readonly text: string; readonly size: number; readonly truncated: boolean; readonly revision: string | null }>;
  /** Refuses when the file changed after the read that gave `revision`. */
  save(chatId: string, input: { readonly path: string; readonly text: string; readonly revision: string }): Promise<{ readonly revision: string }>;
}

export interface MediaFile {
  readonly mimeType: string;
  readonly base64: string;
}

/** At most 25 MB for each file. */
export interface MediaApi {
  /** An image, video or sound that the chat names. */
  readFile(chatId: string, path: string): Promise<MediaFile>;
  attachments(chatId: string): Promise<ReadonlyArray<{ readonly messageId: string; readonly id: string; readonly name: string; readonly mimeType: string; readonly size: number }>>;
  readAttachment(input: { readonly id: string; readonly name: string; readonly mimeType: string }): Promise<MediaFile>;
}

/** What a tool call of a chat drew. Its HTML is untrusted: show it only in a sandboxed frame without `allow-same-origin`. */
export type ChatVisual =
  | {
      readonly kind: "html";
      readonly title: string;
      readonly html: string;
      /** The height that the page needs, in pixels. */
      readonly height: number;
      /** Pairs of a frame width and the height that the page needs at that width. */
      readonly heights: ReadonlyArray<readonly [number, number]>;
    }
  | {
      readonly kind: "app";
      readonly server: string;
      readonly tool: string;
      readonly html: string;
      /** The first script of the page sends it back, so the host knows that its own page speaks. */
      readonly proof: string;
      /** The servers that the page may use. Its own policy in `html` holds it to them. */
      readonly csp?: {
        readonly connectDomains?: readonly string[];
        readonly resourceDomains?: readonly string[];
        readonly frameDomains?: readonly string[];
        readonly baseUriDomains?: readonly string[];
      };
      /** Set when the app asks to write to the clipboard. */
      readonly clipboardWrite?: boolean;
      /** What the app asks for. The screen gives none of them before the user allows it. */
      readonly deviceRights?: ReadonlyArray<"camera" | "microphone" | "geolocation">;
      /** The addresses on this computer that the app asks for. `csp` holds them only after `open` with `allowLocal`. */
      readonly localAddresses?: readonly string[];
      readonly prefersBorder?: boolean;
      /** The input and the result of the call that made the app. */
      readonly arguments: unknown;
      readonly result: unknown;
    };

export interface VisualAppResult {
  readonly content: readonly unknown[];
  readonly structuredContent?: unknown;
  readonly isError?: boolean | undefined;
  readonly _meta?: unknown;
}

/** The colors of the app, in the names that T3 gives to a page: `--background`, `--chart-1` and so on. At most 48, each one a CSS color. */
export interface VisualTheme {
  readonly appearance: "dark" | "light";
  readonly colors: Readonly<Record<string, string>>;
}

/**
 * The visuals of a chat. The last four calls are for an app, and reach only the MCP server that made it.
 * Their `reason` is one of `not-an-app`, `provider-unsupported`, `session-stopped`, `tool-not-callable`, `unsupported-content`, `request-failed`.
 */
export interface VisualsApi {
  open(chatId: string, itemId: string, allowLocal?: boolean): Promise<ChatVisual>;
  /** While it is open, the picture of a page that the agent checks before it shows it has these colors. `onSet` runs when T3 has them. */
  watchTheme(chatId: string, theme: VisualTheme, onSet: (set: true) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** Ask the user before a tool that is not `readOnly`. Never call one that is not `callable`. */
  toolInfo(chatId: string, itemId: string, tool: string): Promise<{ readonly callable: boolean; readonly readOnly: boolean; readonly title?: string | undefined; readonly tool?: unknown }>;
  callTool(chatId: string, itemId: string, tool: string, args: Readonly<Record<string, unknown>>): Promise<VisualAppResult>;
  readResource(chatId: string, itemId: string, uri: string): Promise<{ readonly contents: readonly unknown[] }>;
  /** Replaces what the app told the model before. An empty input clears it. */
  updateModelContext(chatId: string, itemId: string, context: { readonly content?: readonly unknown[]; readonly structuredContent?: Readonly<Record<string, unknown>> }): Promise<void>;
}

/** What the T3 server and its processes do now. */
export interface DiagnosticsReport {
  readonly checkedAt: string;
  /** `startedAt` is null on Windows: there, only T3's monitor lists processes, and it leaves out the server. */
  readonly service: { readonly version: string; readonly system: string; readonly pid: number; readonly startedAt: string | null };
  /**
   * The server first, then its children. `cpu` is percent of one core. `command` is the program without its arguments.
   * On Windows only the children, and empty while the monitor does not run.
   */
  readonly processes: ReadonlyArray<{
    readonly pid: number;
    readonly startedAt: string;
    readonly name: string;
    readonly command: string;
    readonly cpu: number;
    readonly memoryBytes: number;
    readonly canStop: boolean;
  }>;
  /** One sample for each `read` of the last hour. Nothing samples between reads. */
  readonly samples: ReadonlyArray<{ readonly at: string; readonly cpu: number; readonly memoryBytes: number }>;
  /** Null when the server could not read its trace files. */
  readonly errors: readonly DiagnosticsError[] | null;
  readonly logs: ReadonlyArray<{ readonly id: string; readonly at: string; readonly level: "info" | "warning" | "error"; readonly message: string }> | null;
  /** The steps of the server that took long. Null when the server could not read its trace files. */
  readonly slowSteps: SlowSteps | null;
  /** Null when the server could not measure the computer. */
  readonly computer: ComputerLoad | null;
}

export interface SlowSteps {
  /** From this time on, a step counts as slow. */
  readonly thresholdMs: number;
  readonly count: number;
  /** `name` is null when it could hold user text. */
  readonly slowest: ReadonlyArray<{ readonly name: string | null; readonly milliseconds: number; readonly at: string }>;
  readonly frequent: ReadonlyArray<{
    readonly name: string | null;
    readonly count: number;
    readonly failures: number;
    readonly averageMs: number;
    readonly longestMs: number;
  }>;
}

export interface ComputerDisk {
  /** The path of the disk. */
  readonly mount: string;
  /** The name that the computer gives the disk. */
  readonly label: string | null;
  readonly freeBytes: number;
  readonly totalBytes: number;
  /** The engine keeps its data here. */
  readonly storage: boolean;
}

export interface ComputerLoad {
  /** 0 to 100, over all cores. */
  readonly cpu: number | null;
  readonly cores: number;
  readonly memoryFreeBytes: number;
  readonly memoryTotalBytes: number;
  /** The disk that holds the chats. */
  readonly diskFreeBytes: number | null;
  readonly diskTotalBytes: number | null;
  /** The local disks. Empty when the computer does not list them. */
  readonly disks: readonly ComputerDisk[];
  /** The disk gets full, but `shortOf` does not name it yet. */
  readonly diskLow: boolean;
  /** What slows the work down now. */
  readonly shortOf: ReadonlyArray<"memory" | "cpu" | "io" | "disk">;
  /** Null when the computer does not say. */
  readonly power: { readonly onBattery: boolean; readonly charge: number | null; readonly lowPowerMode: boolean } | null;
  /** Null when the computer does not say. */
  readonly heat: "normal" | "fair" | "serious" | "critical" | null;
}

export interface DiagnosticsError {
  readonly id: string;
  /** The step of the server that failed. Null when its name could hold user text. */
  readonly code: string | null;
  readonly message: string;
  readonly count: number;
  readonly lastAt: string;
}

export type HistoryMinutes = 5 | 15 | 30 | 60;

/** What the server's own monitor measured. It measures only while something asks for the history, and a few seconds more. */
export interface DiagnosticsHistory {
  readonly monitor: {
    readonly state: "starting" | "healthy" | "degraded" | "unavailable" | "stopped";
    readonly restarts: number;
    readonly sampledAt: string | null;
  };
  /** Empty while the monitor does not run. `cpu` is percent of one core. The bytes are for the time of the point. */
  readonly points: ReadonlyArray<{
    readonly at: string;
    readonly cpu: number;
    readonly memoryBytes: number;
    readonly readBytes: number;
    readonly writtenBytes: number;
  }>;
  /** The processes that used most in this time, also those that ended. */
  readonly processes: ReadonlyArray<{
    readonly id: string;
    readonly pid: number;
    readonly name: string;
    readonly cpuSeconds: number;
    readonly cpu: number;
    readonly averageCpu: number;
    readonly peakCpu: number;
    readonly peakMemoryBytes: number;
  }>;
}

export interface DiagnosticsApi {
  /** `fresh` reads the error list again now. Without it the list can be 30 seconds old. */
  read(fresh?: boolean): Promise<DiagnosticsReport>;
  history(minutes: HistoryMinutes): Promise<DiagnosticsHistory>;
  /** Starts the monitor again after it stopped. */
  retryMonitor(): Promise<void>;
  /** Only a child of the server. `startedAt` comes from `read`, so a reused process id is refused. */
  stopProcess(pid: number, startedAt: string): Promise<void>;
  openLogs(): Promise<void>;
}

export type TraceSignal = "traces" | "metrics" | "logs";

/** The user's own OpenTelemetry server. An empty address is off. Nothing goes out while all three are empty. */
export interface TraceServer {
  /** T3 hides a password in an address. The hidden form can be sent back. */
  readonly saved: Readonly<Record<TraceSignal, string>>;
  /** The addresses that this start of the server uses. */
  readonly running: Readonly<Record<TraceSignal, string>>;
}

export type TraceServerCheck =
  | { readonly state: "connected"; readonly milliseconds: number }
  | { readonly state: "rejected"; readonly status: number }
  | { readonly state: "timed_out" | "unreachable" };

export interface TraceServerApi {
  read(): Promise<TraceServer>;
  /** Takes effect at the next start of the engine. */
  save(change: Partial<Record<TraceSignal, string>>): Promise<TraceServer>;
  /** Sends one empty report to this address, and to no other. */
  check(signal: TraceSignal, url: string): Promise<TraceServerCheck>;
}

/** One year of the chats that the engine ran. A part is missing when there is too little for it. No chat names or ids. */
export interface WrappedReport {
  readonly year: number;
  readonly prompts: number;
  readonly chatsDone: number;
  readonly daily: ReadonlyArray<{ readonly day: string; readonly prompts: number }>;
  /** The share of each model family (0 to 1) in each part of the year. Null when a part has too few prompts. */
  readonly families?: ReadonlyArray<{
    readonly start: string;
    readonly shares: Readonly<Record<string, number>> | null;
  }>;
  /** The computers in this year, with this one. `missing`: names of linked computers that were not read. */
  readonly computers?: { readonly read: number; readonly missing: readonly string[] };
  /** Spend on these computers in all tools, and the part that ran here. Not `complete`: more was spent than was read. */
  readonly allTools?: { readonly totalUsd: number; readonly ownUsd: number; readonly complete: boolean };
  /** Spend on each computer, most first. Only with two or more, and only where `allTools` has nothing to say. */
  readonly byComputer?: ReadonlyArray<{ readonly name: string; readonly usd: number }>;
  /** The hours from the release of a model to the first prompt to it, quickest first. */
  readonly launches?: ReadonlyArray<{ readonly model: string; readonly hours: number }>;
  readonly mainModels?: ReadonlyArray<{ readonly model: string; readonly days: number }>;
  readonly spend?: {
    readonly since: string;
    readonly totalUsd: number;
    readonly models: ReadonlyArray<{ readonly model: string; readonly usd: number }>;
    readonly restUsd: number;
    /** Spend in the last 30 days of the year summary. Missing when it is less than a dollar. */
    readonly recentUsd?: number;
    /** The place of `recentUsd` among other people. Only in the top 10%. */
    readonly topPercent?: number;
    readonly peakDay?: { readonly day: string; readonly usd: number };
  };
  readonly handoffs?: ReadonlyArray<{ readonly from: string; readonly to: string; readonly tasks: number }>;
  readonly hours?: { readonly prompts: readonly number[]; readonly quiet?: { readonly from: number; readonly length: number } };
  readonly peakAgents: number;
  readonly away?: {
    readonly start: number;
    readonly end: number;
    readonly agentHours: number;
    readonly runs: ReadonlyArray<{ readonly start: number; readonly end: number }>;
  };
  readonly longestChat?: { readonly prompts: number; readonly days: ReadonlyArray<{ readonly day: string; readonly prompts: number }> };
  readonly workday?: { readonly day: string; readonly agentHours: number; readonly chats: readonly number[] };
  /** The days of the comparisons with other people, both included. Only with a comparison. */
  readonly compared?: { readonly from: string; readonly to: string };
  /** The places in the top 10%, rarest first. `typical` is the median of the others. Shares are 0 to 1. */
  readonly rankings?: ReadonlyArray<{
    readonly stat: "agents" | "handoffs" | "minutes" | "busiest_day" | "night" | "early" | "weekend" | "phone";
    readonly value: number;
    readonly typical: number;
    readonly topPercent: number;
  }>;
  /** The share of people who started later, from 0 to 100. */
  readonly startedBeforePercent?: number;
  readonly title:
    | "controller"
    | "manager"
    | "absent_boss"
    | "sprinter"
    | "night_shift"
    | "opening_shift"
    | "weekend_shift"
    | "remote_worker"
    | "free_agent"
    | "regular";
}

export interface WrappedApi {
  /** `timeZone` is an IANA name, for example `Europe/Paris`. */
  read(timeZone: string): Promise<WrappedReport>;
}

export type LocalDevicePlatform = "ios" | "android";
export type DeviceOrientation = "portrait" | "landscape_left" | "portrait_upside_down" | "landscape_right";
export type DeviceButtonName = "home" | "back" | "recents";

export interface LocalDevice {
  /** `host/device` for a device of another host. */
  readonly id: string;
  readonly host: string;
  readonly name: string;
  readonly version: string;
  readonly platform: LocalDevicePlatform;
  /** A real phone. Only its owner can turn it on or off. */
  readonly physical: boolean;
  readonly state: "off" | "starting" | "on";
}

/** A place that devices come from. */
export interface DeviceHost {
  readonly id: string;
  readonly name: string;
  readonly kind: "local" | "ssh" | "expo" | "simlock";
  readonly status: "off" | "preparing" | "ready" | "failed";
  readonly platforms: readonly LocalDevicePlatform[];
  /** What the programs of this host said about a problem, in their own words. A host that is ready can have one too. */
  readonly detail?: string;
  /** The platforms whose list of devices may miss some. */
  readonly incomplete?: readonly LocalDevicePlatform[];
  /** Absent until T3 looked at the programs of this host. */
  readonly tools?: { readonly hub: DeviceToolVersion; readonly agent: DeviceToolVersion };
}

export interface DeviceToolVersion {
  readonly requiredVersion: string;
  readonly installedVersions: readonly string[];
  readonly runningVersion: string | null;
}

/** What a device says about itself. A setting that it does not have, or that T3 could not read, is absent. */
export interface DeviceDetail {
  readonly settings: {
    readonly appearance?: "light" | "dark";
    readonly textSize?: DeviceTextSize;
    readonly reduceMotion?: boolean;
    readonly increaseContrast?: boolean;
    readonly reduceTransparency?: boolean;
    readonly showBorders?: boolean;
    readonly voiceOver?: boolean;
    readonly liquidGlass?: "clear" | "tinted";
    readonly colorFilter?: DeviceColorFilter;
    readonly networkEnabled?: boolean;
  };
  readonly foregroundApp: { readonly appId: string } | null;
}

export type DeviceTextSize = "small" | "default" | "large" | "extra-large";
export type DeviceColorFilter = "none" | "grayscale" | "red-green" | "green-red" | "blue-yellow";
export type DeviceToggle = "reduceMotion" | "increaseContrast" | "reduceTransparency" | "showBorders" | "voiceOver" | "networkEnabled";
export type DevicePermission =
  | "camera" | "microphone" | "photos" | "contacts" | "calendar" | "reminders" | "location" | "notifications" | "motion" | "media-library" | "faceid";

export type DeviceAction =
  | { readonly type: "setAppearance"; readonly value: "light" | "dark" }
  | { readonly type: "setTextSize"; readonly value: DeviceTextSize }
  | { readonly type: "setToggle"; readonly setting: DeviceToggle; readonly value: boolean }
  | { readonly type: "setLiquidGlass"; readonly value: "clear" | "tinted" }
  | { readonly type: "setColorFilter"; readonly value: DeviceColorFilter }
  | { readonly type: "setOrientation"; readonly value: DeviceOrientation }
  | { readonly type: "setLocation"; readonly latitude: number; readonly longitude: number }
  | { readonly type: "clearLocation" }
  | { readonly type: "setPermission"; readonly appId: string; readonly permission: DevicePermission; readonly decision: "grant" | "revoke" | "reset" }
  | { readonly type: "openUrl"; readonly url: string }
  | { readonly type: "launchApp"; readonly appId: string }
  | { readonly type: "terminateApp"; readonly appId: string }
  | { readonly type: "shake" }
  | { readonly type: "sendPush"; readonly appId: string; readonly payload: string };

/** One named thing on the screen, with its place from 0 to 1. */
export interface DeviceElement {
  readonly label: string;
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
}

export interface DeviceFold {
  readonly closed: boolean;
  /** Degrees, 180 is open. Null when the phone does not tell. */
  readonly angle: number | null;
}

export type DeviceEvent =
  /** The app in front changed. Null is the home screen. */
  | { readonly type: "app"; readonly appId: string | null }
  | { readonly type: "log"; readonly reset: boolean; readonly entries: ReadonlyArray<{ readonly id: string; readonly time: string; readonly text: string }> };

export interface DeviceEventsSession {
  detach(): void;
}

export interface DeviceToolsApi {
  detail(target: DeviceTarget): Promise<DeviceDetail>;
  /** Answers with the settings after the change. */
  act(target: DeviceTarget, action: DeviceAction): Promise<DeviceDetail>;
  elements(target: DeviceTarget): Promise<readonly DeviceElement[]>;
  /** Null for a phone that does not fold. */
  fold(target: DeviceTarget): Promise<DeviceFold | null>;
  setFold(target: DeviceTarget, closed: boolean): Promise<DeviceFold>;
  /** iPhone simulators only. */
  openEvents(target: DeviceTarget, onEvent: (event: DeviceEvent) => void): Promise<DeviceEventsSession>;
}

/** A source that the user added. Its token is never here. */
export type DeviceSource =
  | { readonly kind: "ssh"; readonly id: string; readonly name: string; readonly address: string; readonly port?: number; readonly keyFile?: string }
  | { readonly kind: "expo"; readonly id: string; readonly name: string; readonly appId?: string; readonly maxMinutes: number; readonly idleMinutes: number; readonly maxDevices: number }
  | { readonly kind: "simlock"; readonly id: string; readonly name: string; readonly address: string; readonly maxDevices: number; readonly maxMinutes: number };

/** Without a token, a saved source keeps its own. A new one needs it. */
export type DeviceSourceInput = DeviceSource & { readonly token?: string | SecretReference };

export interface DeviceHostsApi {
  list(): Promise<readonly DeviceSource[]>;
  /** `invalid` has the name of the wrong field in `reason`. */
  save(source: DeviceSourceInput): Promise<void>;
  remove(sourceId: string): Promise<void>;
  /** Tells whose token this is, before the source is saved. */
  check(input: { readonly kind: "expo" | "simlock"; readonly token: string | SecretReference; readonly address?: string }): Promise<{ readonly signedInAs: string; readonly apps: ReadonlyArray<{ readonly id: string; readonly name: string }> }>;
  /** Connects to a computer over SSH, before the source is saved. */
  testComputer(source: DeviceSourceInput): Promise<{ readonly thisComputer: boolean; readonly platforms: ReadonlyArray<"ios" | "android"> }>;
  retry(sourceId: string): Promise<void>;
  inspectTools(): Promise<void>;
  updateTool(tool: "hub" | "agent"): Promise<void>;
  finishSetUp(): Promise<void>;
  /** Turns the devices off, also for the agents. */
  turnOff(): Promise<void>;
  /** Stops every simulator and emulator that runs, and tells which did not stop. */
  stopAll(): Promise<{ readonly failed: readonly string[] }>;
}

export interface DevicesState {
  /** False until `setUp`. T3 looks for no device before that. */
  readonly enabled: boolean;
  readonly status: "off" | "preparing" | "ready" | "failed";
  readonly devices: readonly LocalDevice[];
  /** What a platform misses on this computer. A platform that T3 did not check yet is not here. */
  readonly platforms: ReadonlyArray<{ readonly platform: LocalDevicePlatform; readonly gap: "xcode" | "ios_runtime" | "android_sdk" | "android_device" | null }>;
  readonly agentsAllowed: boolean;
  readonly hosts: readonly DeviceHost[];
  /** False until the user finished the setup once. */
  readonly setUpDone: boolean;
  /** T3 can update the programs of the hosts. */
  readonly toolsUpdate: boolean;
}

export interface DeviceTarget {
  /** The chat that shows the device. Absent in the settings. */
  readonly chatId?: string;
  readonly deviceId: string;
  readonly platform: LocalDevicePlatform;
}

/** A place on the screen as the user sees it, from 0 to 1. */
export interface DevicePoint {
  readonly x: number;
  readonly y: number;
}

/** How a simulator with a hinge stands. The first three are folds, the other two stand on the table. */
export type FoldPosition = "closed" | "book" | "open" | "laptop" | "tent";

export type DeviceInput =
  | { readonly type: "touch"; readonly from: DevicePoint; readonly to: DevicePoint }
  /** `KeyboardEvent.key`. */
  | { readonly type: "key"; readonly key: string }
  | { readonly type: "button"; readonly button: DeviceButtonName }
  | { readonly type: "rotate" }
  | { readonly type: "fold"; readonly position: FoldPosition }
  /** Asks for a new key frame, when the reader dropped frames. */
  | { readonly type: "refresh" };

/** The H.264 video of a screen. All `data` is base64. */
export type DeviceScreenEvent =
  | { readonly type: "config"; readonly codec: string; readonly description?: string }
  | { readonly type: "frame"; readonly key: boolean; readonly timestamp: number; readonly data: string }
  /** A JPEG to show until the first frame. */
  | { readonly type: "image"; readonly data: string }
  /** iOS only. The video does not turn with the phone, so the reader turns it. */
  | {
      readonly type: "screen";
      readonly width: number;
      readonly height: number;
      readonly orientation: DeviceOrientation;
      /** Only a simulator with a hinge has it. `angle` is 0 (closed) to 180 (open). */
      readonly hinge?: { readonly angle: number; readonly stand: "laptop" | "tent" | null };
    }
  | { readonly type: "input"; readonly ready: boolean }
  /** The device or its stream is gone. Nothing comes after it. */
  | { readonly type: "ended" };

export interface DeviceScreenSession {
  reply(input: DeviceInput): Promise<void>;
  /** Leaves the screen. The device stays on. */
  detach(): void;
}

export interface DevicesApi {
  watch(onChange: (state: DevicesState) => void, onError: (error: LocalChatError) => void): () => void;
  /** Turns device support on. The first time, T3 downloads its device tools. */
  setUp(): Promise<void>;
  refresh(): Promise<void>;
  /** Also for the agents of a chat: they get T3's device tools from their next session on. */
  setAgentsAllowed(allowed: boolean): Promise<void>;
  /** Resolves when the device is on. An Android emulator gets another id when it starts. */
  start(target: DeviceTarget): Promise<{ readonly deviceId: string }>;
  stop(target: DeviceTarget): Promise<void>;
  picture(target: DeviceTarget): Promise<MediaFile>;
  openScreen(target: DeviceTarget, onEvent: (event: DeviceScreenEvent) => void): Promise<DeviceScreenSession>;
  /** The agents' access to the devices, for all and for one folder. */
  agentAccess(folder?: string): Promise<BrowserAccess>;
  /** `on: null` makes the folder follow the general choice again. */
  setAgentAccess(choice: { readonly on: boolean | null; readonly folder?: string }): Promise<BrowserAccess>;
}

/** One address that a phone can use for this computer. */
export interface PhoneAddress {
  readonly kind: "network" | "tailscale";
  readonly url: string;
}

/** A pairing link that nobody used yet. It does not hold the code. */
export interface PairingLinkInfo {
  readonly id: string;
  readonly label?: string;
  /** What the link gives, by T3's names. A link from before the permissions can have none. */
  readonly scopes?: readonly string[];
  readonly createdAt: string;
  readonly expiresAt: string;
}

export interface PairedDevice {
  readonly id: string;
  /** The name that the link or the device gave. */
  readonly label?: string;
  readonly kind: "mobile" | "tablet" | "desktop" | "other";
  readonly os?: string;
  readonly connected: boolean;
  readonly pairedAt: string;
  readonly lastSeenAt: string | null;
}

export interface PhoneAccessState {
  /** Devices on the same network can reach T3. */
  readonly network: boolean;
  /** Tailscale gives T3 an HTTPS address. */
  readonly tailscale: boolean;
  readonly tailscalePort: number;
  /** False when another program started T3. */
  readonly canChange: boolean;
  /** The organization of this computer does not allow other devices. The saved choice has no effect. */
  readonly blocked: boolean;
  /** What a phone can use now. T3 lists the HTTPS address of Tailscale only after it answers. */
  readonly addresses: readonly PhoneAddress[];
  /** Whether a pairing link also opens Skynet in a browser. `port_in_use`: another program has the port of the web screens. */
  readonly browser: "open" | "port_in_use" | "none";
  /** Why a browser cannot open the web screens at the Tailscale address now. The other addresses work. */
  readonly browserTailscale?: "starting" | "failed";
  readonly links: readonly PairingLinkInfo[];
  readonly devices: readonly PairedDevice[];
  /** Other computers that can use this one. */
  readonly computers: readonly PairedDevice[];
  /** Other apps that the user let in, see `outsideApps`. */
  readonly apps: readonly PairedDevice[];
}

/** T3's own phone app on this computer's chats. */
export interface PhoneAccessApi {
  watch(onChange: (state: PhoneAccessState) => void, onError: (error: LocalChatError) => void): () => void;
  /** Starts T3 again and resolves when it runs. `refused` with reason `port_in_use` or `not_started`: nothing changed. */
  setNetworkAccess(enabled: boolean): Promise<void>;
  /** The same restart. `port` is the HTTPS port of Tailscale; without it, the last one. */
  setTailscale(choice: { readonly enabled: boolean; readonly port?: number }): Promise<void>;
  /** Secret: `url` and `appUrl` hold the one-time code, and no other call gives it again. `scopes`: what the device may do, in the names of T3. */
  createLink(input: { readonly address: string; readonly label?: string; readonly scopes: readonly string[] }): Promise<{ readonly id: string; readonly url: string; readonly appUrl: string; readonly expiresAt: string }>;
  cancelLink(linkId: string): Promise<void>;
  revokeDevice(deviceId: string): Promise<void>;
  /** Also cancels the open links. Computers and apps stay. */
  revokeAllDevices(): Promise<void>;
}

/** The most that another computer or another app may do here: only read, or work up to this permission mode. */
export const LINK_ACCESS = ["read-only", "approval-required", "auto-accept-edits", "auto", "full-access"] as const;
export type LinkAccess = (typeof LINK_ACCESS)[number];

/** The picture of a computer. */
export const COMPUTER_KINDS = ["desktop", "laptop", "mac-mini", "mac-studio", "server", "cloud", "linux"] as const;
export type ComputerKind = (typeof COMPUTER_KINDS)[number];

/** How the user's other computers see this one. */
export interface ThisComputer {
  readonly name: string;
  /** False: the name of the machine. */
  readonly ownName: boolean;
  readonly kind: ComputerKind;
  /** What T3 found out by itself. */
  readonly foundKind: ComputerKind;
  /** The linked computers can open the servers that run here. */
  readonly previewTunnel: boolean;
}

/** A computer that this one can use. */
export interface LinkedComputer {
  readonly environmentId: string;
  readonly name: string;
  readonly address: string;
  /** What this computer may do there. */
  readonly access: LinkAccess;
  readonly status: "online" | "offline" | "expired";
  readonly expiresAt: string;
  readonly lastSeenAt: string | null;
  /** An import of CLI sessions there did not end. Its chats can still have full access there, and take no message from here. */
  readonly unfinishedImport: boolean;
}

/** `reason` of an error of `computerLinks`. */
export type LinkProblem = "not_a_code" | "unreachable" | "code_refused" | "old_app" | "self" | "disabled" | "unknown";

/** A chat of a linked computer. `movedChat` takes its `id`. */
export type LinkedChat = Pick<ChatSummary, "id" | "title" | "folder" | "status" | "needsAnswer" | "updatedAt">;

/** `computers` holds the environment ids that have it, and `here` for this computer. */
export interface LinkedChoice {
  readonly key: string;
  readonly name: string;
  readonly computers: readonly string[];
}

export interface LinkedStartOptions {
  /** `folders` are the folders of the project on this computer. */
  readonly projects: ReadonlyArray<LinkedChoice & { readonly folders: readonly string[] }>;
  readonly models: ReadonlyArray<LinkedChoice & { readonly accountName: string }>;
  /** Linked computers with full access that did not answer. */
  readonly missing: readonly string[];
}

export interface LinkedStartInput {
  /** The id of the new chat. A repeat with the same id gives the same chat. */
  readonly chatId: string;
  /** Two `key`s of `startOptions`. */
  readonly project: string;
  readonly model: string;
  readonly text: string;
  readonly permissionMode: PermissionMode;
  /** How much each computer is preferred, from 0 (never) to 100, by the ids of `startOptions`. The normal weight is 50. */
  readonly weights?: Readonly<Record<string, number>>;
  /** The computer that the user picked, by its id in `startOptions`. Its load and its weight then do not count. */
  readonly computer?: string;
  readonly options?: ModelChoice["options"];
  readonly interactionMode?: InteractionMode;
  readonly attachments?: SendInput["attachments"];
  /** The chat gets its own new worktree. Without `baseRef` on that computer, its default branch is the base. */
  readonly worktree?: { readonly baseRef?: string; readonly fromOrigin?: boolean };
}

/** `id` is null when the chat belongs on this computer. The app then starts the chat itself, with `here`. */
export type LinkedStart =
  | { readonly id: string; readonly name: string }
  | { readonly id: null; readonly name: string; readonly here: { readonly folder: string; readonly model: ModelChoice } };

/** Links to other computers of the user, straight over their own network. A link works one way. */
export interface ComputerLinksApi {
  /** Asks each computer if it answers. */
  list(): Promise<readonly LinkedComputer[]>;
  here(): Promise<ThisComputer>;
  /** An empty name brings the name of the machine back. */
  changeHere(change: { readonly name: string } | { readonly kind: ComputerKind } | { readonly previewTunnel: boolean }): Promise<ThisComputer>;
  /** The name and the picture that the linked computers have now, by their ids. Only those with full access that answer. */
  looks(): Promise<Readonly<Record<string, Pick<ThisComputer, "name" | "kind">>>>;
  /** The linked computers that have a load to tell now, as `KeepAwakeApi.load` does. Only those with full access that answer. */
  loads(): Promise<readonly LinkedLoad[]>;
  /** A one-time code for another computer, which then can use this one. Secret: no call gives it again. `phoneAccess.cancelLink` ends it. `name` is the name of this computer that the code carries. */
  invite(input: { readonly address: string; readonly access: LinkAccess }): Promise<{ readonly id: string; readonly code: string; readonly expiresAt: string; readonly name: string }>;
  /**
   * A one-time code that links another computer to `environmentId`, a computer that this one uses with full access. Secret, as with `invite`.
   * Nothing here can end it before it expires. Fails with a `LinkProblem` as `reason`. `name` is the name of that computer.
   */
  inviteTo(environmentId: string, access: LinkAccess): Promise<{ readonly code: string; readonly expiresAt: string; readonly name: string }>;
  /** Uses a code of another computer. */
  connect(code: string): Promise<{ readonly environmentId: string; readonly name: string }>;
  /**
   * `endedThere` is false when the other computer did not hear of it. It first tries to end an import there.
   * With `unfinishedImport` chats there can keep full access, until the computers are linked again.
   */
  disconnect(environmentId: string): Promise<{ readonly endedThere: boolean; readonly unfinishedImport: boolean }>;
  /** The chats of a computer that is linked with full access, newest first. Fails with a `LinkedChatProblem` as `reason`. */
  chats(environmentId: string): Promise<readonly LinkedChat[]>;
  /** The ports of linked computers that are open here now. */
  ports(): Promise<readonly LinkedPort[]>;
  /** A server on that port there then answers here on `localhost`, as with `movedChat.openPort`. Fails with an `OpenPortProblem` as `reason`. */
  openPort(environmentId: string, port: number): Promise<{ readonly localPort: number }>;
  /** It also closes when the other computer is off. */
  closePort(environmentId: string, port: number): Promise<void>;
  /** What a chat can start with on the linked computers, and which of it this computer has too. */
  startOptions(): Promise<LinkedStartOptions>;
  /** Starts a chat on the computer with the lowest load of those that have the project and the model. */
  start(input: LinkedStartInput): Promise<LinkedStart>;
}

/** An address that the other computer can clone from. It never has a password in it. */
export interface ProjectCopyAddress {
  readonly protocol: "ssh" | "https" | "other";
  readonly url: string;
}

export interface ProjectCopyTarget {
  readonly environmentId: string;
  readonly name: string;
  /** The folder there that T3 proposes. `~` is the home folder there. */
  readonly destination: string;
}

/** A file that Git ignores, so a clone does not have it. */
export interface ProjectCopyFile {
  readonly path: string;
  readonly bytes: number;
  readonly tooLarge: boolean;
  /** A settings file, such as `.env`, that a project most often needs. */
  readonly usual: boolean;
}

export interface ProjectCopyFailure {
  readonly path: string;
  /** `not_sent`: the copy ended first, or the user cancelled it. */
  readonly reason: "too_large" | "not_read" | "not_written" | "not_sent";
}

export interface ProjectCopy {
  readonly environmentId: string;
  readonly computer: string;
  /** The clone on the other computer. */
  readonly clone: RepositoryClone;
  /** They wait until the clone is done. */
  readonly files: "none" | "waiting" | "copying" | "done" | "failed";
  readonly failures: readonly ProjectCopyFailure[];
  /** False when the link ended first. The files did not go then. */
  readonly linked: boolean;
  /** The user cancelled. No file goes, and the clone there stops as soon as that computer answers. */
  readonly stopping: boolean;
  /** The clone ended and its project is not there. Only a new copy can help. */
  readonly gone: boolean;
}

/** Copies of a project to computers that are linked with full access. This process forgets them when it ends. */
/** One folder of a computer and the folders in it. */
export interface FolderLevel {
  readonly path: string;
  /** The folder above. Null at the top. */
  readonly parent: string | null;
  readonly folders: ReadonlyArray<{ readonly name: string; readonly path: string }>;
}

export interface ProjectCopiesApi {
  /** The folders in a folder of a linked computer. An empty path, or `~`, is the home folder there. */
  browse(input: { readonly environmentId: string; readonly path: string }): Promise<FolderLevel>;
  /** The first address is the project's own. Without one there are no targets. A computer that has the project is no target. */
  prepare(input: { readonly folder: string }): Promise<{ readonly addresses: readonly ProjectCopyAddress[]; readonly targets: readonly ProjectCopyTarget[] }>;
  files(input: { readonly folder: string; readonly query?: string }): Promise<{ readonly files: readonly ProjectCopyFile[]; readonly truncated: boolean }>;
  /** Git there uses its own sign-in. `files` are paths in the project, 200 at most. */
  start(input: { readonly folder: string; readonly environmentId: string; readonly protocol: ProjectCopyAddress["protocol"]; readonly destination: string; readonly files: readonly string[] }): Promise<{ readonly environmentId: string; readonly id: string }>;
  /** The chosen files stay here at once, also when the other computer is away. False when the clone is over. */
  cancel(environmentId: string, clone: string): Promise<boolean>;
  /** Starts a clone that failed or stopped again. After a clone that is done, it sends the files of `failures` again. False when there is nothing to try. */
  retry(environmentId: string, clone: string): Promise<boolean>;
  /** Takes a copy off the list when it is over or the other computer is away. A clone that failed or stopped also goes there, if that computer answers. */
  dismiss(environmentId: string, clone: string): Promise<void>;
  watch(onChange: (copies: readonly ProjectCopy[]) => void, onError: (error: LocalChatError) => void): Unsubscribe;
}

/** An editor of this computer that T3 can start. `file-manager` is the Finder, or what the computer has in its place. */
export interface CodeEditor {
  readonly id: string;
  readonly name: string;
}

export interface EditorsApi {
  /** Only the ones that T3 found on this computer. */
  list(): Promise<readonly CodeEditor[]>;
  /** Opens the folder, or a file in it. The file is a path in the folder. The file manager only shows it. */
  open(input: { readonly folder: string; readonly editor: string; readonly file?: string; readonly line?: number }): Promise<void>;
  /**
   * The link that opens the folder, or a file in it, over SSH in VS Code on another computer.
   * Null while this computer has no SSH address that the other one can use.
   */
  link(place: { readonly folder: string; readonly file?: string }): Promise<string | null>;
}

export interface TriageApi {
  /**
   * Writes T3's files for a chat that looks for the cause of a problem, and gives the first message of that chat.
   * T3 then gets its own public source code from GitHub. It sends nothing of the user.
   */
  prepare(client: { readonly version: string; readonly os: string }): Promise<{ readonly prompt: string }>;
}

/** A port of a linked computer, and the port of this computer that leads to it. */
export interface LinkedPort {
  readonly environmentId: string;
  readonly port: number;
  readonly localPort: number;
}

/** A host of the user's own SSH files. Only its name and address are read, never a key. */
export interface SshHost {
  /** What the user types after `ssh`. */
  readonly alias: string;
  readonly hostname: string;
  readonly port: number | null;
  readonly source: "ssh-config" | "known-hosts";
}

/**
 * `host_key`: this computer does not know the other one yet. `host_key_changed`: it answers with another key than before.
 * `password`: the other computer refused the sign-in. `start_failed`: the engine did not install or start there.
 * `disabled`: the policy of the organization allows no linked computers.
 */
export type SshProblem = "host_key" | "host_key_changed" | "password" | "unreachable" | "start_failed" | "self" | "link_refused" | "disabled" | "unknown";

export interface SshFailure {
  readonly reason: SshProblem;
  /** What `ssh` or the other computer said, in English. */
  readonly detail: string | null;
  /** For a host key: the command that the user runs in a terminal to check it. */
  readonly command: string | null;
}

export interface SshComputer {
  readonly environmentId: string;
  readonly name: string;
  /** A Linux system in WSL on this Windows computer. `host` is its name there. */
  readonly wsl: boolean;
  readonly host: string;
  readonly username: string | null;
  readonly port: number | null;
  readonly status: "connected" | "connecting" | "offline" | "needs_password";
  readonly problem: SshFailure | null;
}

export interface SshComputersState {
  readonly computers: readonly SshComputer[];
  /** The computer that the user adds now, or the last one that failed. */
  readonly adding: { readonly host: string; readonly wsl: boolean; readonly problem: SshFailure | null } | null;
  /** `ssh` waits for a password or the passphrase of a key. `attempt` starts at 1. */
  readonly prompt: { readonly id: string; readonly destination: string; readonly username: string | null; readonly attempt: number } | null;
}

export interface SshComputerInput {
  /** A name of the user's SSH file, an address, or `user@address`. */
  readonly host: string;
  readonly username?: string;
  readonly port?: number;
  /** The user read what gets installed on the other computer, and agreed. */
  readonly agreed: true;
}

/** A Linux system that runs in WSL on this Windows computer. */
export interface WslDistro {
  readonly name: string;
  readonly isDefault: boolean;
}

/**
 * `no_wsl`: this computer has no WSL. `not_added`: Skynet runs no engine in that Linux system. `wsl_offline`: it does not
 * answer now. `no_folder`: the Linux system has no such folder.
 */
export type WslFolderProblem = "no_wsl" | "not_added" | "wsl_offline" | "no_folder";

/** A folder that the engine in a Linux system can use. */
export interface WslFolder {
  readonly environmentId: string;
  readonly name: string;
  /** For `computerLinks.start`. */
  readonly project: string;
  /** How Windows names it: `\\wsl.localhost\<system>\...`. */
  readonly folder: string;
}

/** Other computers over SSH. The engine starts there, a tunnel leads to it, and a computer link with full access uses the tunnel. */
export interface SshComputersApi {
  hosts(): Promise<readonly SshHost[]>;
  watch(onState: (state: SshComputersState) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** Returns at once. `watch` tells how it goes. */
  add(input: SshComputerInput): Promise<void>;
  /** Null when this computer has no WSL. */
  distros(): Promise<readonly WslDistro[] | null>;
  /** The same as `add` for a Linux system in WSL, which needs no tunnel and no password. */
  addWsl(input: { readonly distro: string; readonly agreed: true }): Promise<void>;
  /** The home folder of the Linux user, as Windows names it. */
  wslHome(environmentId: string): Promise<string>;
  /**
   * Makes a folder ready for chats in its Linux system. `environmentId` is for a folder of Windows, which that system
   * reaches too. Fails with a `WslFolderProblem` or a `LinkedChatProblem` as the reason.
   */
  openWslFolder(input: { readonly folder: string; readonly environmentId?: string }): Promise<WslFolder>;
  /** Stops an add, or takes a failed one away. */
  cancelAdd(): Promise<void>;
  /** The secret stays in memory until the engine stops. */
  answer(promptId: string, secret: string): Promise<void>;
  dismissPrompt(promptId: string): Promise<void>;
  reconnect(environmentId: string): Promise<void>;
  /** `stoppedThere` is false when the engine there may still run. What was installed there stays. `unfinishedImport`: see `ComputerLinksApi.disconnect`. */
  remove(environmentId: string): Promise<{ readonly stoppedThere: boolean; readonly unfinishedImport: boolean }>;
}

/** An app on this computer that waits for the user's answer. */
export interface OutsideAppRequest {
  readonly id: string;
  /** What the app calls itself. */
  readonly name: string;
  /** Where the browser goes after the answer. */
  readonly returnsTo: string;
}

export interface OutsideAppsState {
  readonly enabled: boolean;
  /** What an app connects to. Only this computer reaches it. Null while it is off. */
  readonly url: string | null;
  /** Another program has the port of the saved address. */
  readonly portTaken: boolean;
  readonly requests: readonly OutsideAppRequest[];
}

/** Other agent apps on this computer that use the engine's own tools. Off by default. */
export interface OutsideAppsApi {
  watch(onChange: (state: OutsideAppsState) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** `refused` with reason `port_taken`: another program has the port. */
  setEnabled(enabled: boolean): Promise<void>;
  allow(requestId: string, access: LinkAccess): Promise<void>;
  deny(requestId: string): Promise<void>;
}

/**
 * What another device or the internet needs to reach this computer from outside the home network. T3 calls it T3 Connect.
 * A service of another company carries it, so nothing starts before the user signs in and turns something on.
 */
export type ConnectSignIn =
  | { readonly status: "signed_out" }
  /** The user opens `url` in a browser and checks that it shows `code`. */
  | { readonly status: "waiting"; readonly code: string; readonly url: string; readonly expiresAt: string }
  | { readonly status: "signed_in"; readonly account: string | null };

/** The last check of the address from outside. */
export type ConnectReach =
  | { readonly status: "reachable"; readonly checkedAt: string }
  | { readonly status: "unreachable"; readonly checkedAt: string; readonly cause: string };

export interface ConnectLink {
  /** The service made this computer's link invalid. Turn it on again. */
  readonly revoked: boolean;
  /** A public address leads to this computer. */
  readonly tunnel: boolean;
  /** Work of the agents goes to the user's phone as notifications. */
  readonly publish: boolean;
  /** The service keeps webhook calls while this computer is off. Null: this T3 cannot do it. */
  readonly holdWebhooks: boolean | null;
  /** The phone's lock screen shows the work. T3 does not tell this choice, so it is the last one made here. */
  readonly liveActivities: boolean;
  /** The public address, for example `https://name.example`. */
  readonly address: string | null;
  /** Where a cloud agent finds this computer's tools. */
  readonly toolsUrl: string | null;
  readonly reach: ConnectReach | null;
}

/** A device that came through the service. The user compares `code` with the one on that device. */
export interface ConnectDevice {
  /** Of the request while it waits, and then of the device's key. */
  readonly id: string;
  readonly code: string;
  readonly label?: string;
  readonly os?: string;
  readonly approvedAt?: string;
}

/** A computer that has a link with the user's account at the service. */
export interface AccountComputer {
  readonly id: string;
  readonly name: string;
  /** Null: the service gives this computer no public address. */
  readonly address: string | null;
  readonly linkedAt: string;
  /** This computer. */
  readonly here: boolean;
}

/** Another computer that asks to join the user's account (`t3 connect --for`). */
export interface JoinRequest {
  readonly id: string;
  /** The user compares it with the code on that computer. Null: its key does not fit, so it cannot be allowed. */
  readonly code: string | null;
  /** What the computer says about itself. Nobody checked it. */
  readonly name: string;
  readonly system: string;
  readonly version: string;
  /** Place and network that the service saw. */
  readonly seenFrom: string | null;
  /** False: the user allowed it, and that computer did not finish yet. */
  readonly waits: boolean;
  readonly createdAt: string;
  readonly expiresAt: string;
}

/**
 * The second sign-in, by a code in an email. The service asks for it before one computer may open another one.
 * It is only in memory and ends with the first sign-in or with the engine.
 */
export type EmailSignIn =
  | { readonly status: "off" }
  /** The code is on its way to `email`. */
  | { readonly status: "code_sent"; readonly email: string }
  | { readonly status: "signed_in"; readonly email: string };

/** `waiting`: the other computer must approve this one first. The user compares `code` there, and then connects again. */
export type ConnectedComputer = { readonly status: "connected"; readonly name: string } | { readonly status: "waiting"; readonly code: string };

export interface ConnectState {
  /** False: this build has no address of the service. Nothing is sent. */
  readonly configured: boolean;
  /** Host that gets the data, and the host of the sign-in. */
  readonly service: string | null;
  readonly signInHost: string | null;
  /** The public settings, for a page of the user's own that signs in by itself. T3 gives them to such a page under this name. */
  readonly connectConfig: { readonly clerkPublishableKey: string; readonly clerkJwtTemplate: string; readonly relayUrl: string } | null;
  readonly signIn: ConnectSignIn;
  /** Null: this computer has no link. */
  readonly link: ConnectLink | null;
  /** Off by default, as in T3: each device that signs in to the same account gets access. On: it waits for the user. */
  readonly approveDevices: boolean;
  readonly waiting: readonly ConnectDevice[];
  readonly trusted: readonly ConnectDevice[];
  /** Of the account. Null: signed out, or the service did not give the list yet. */
  readonly computers: readonly AccountComputer[] | null;
  readonly emailSignIn: EmailSignIn;
  readonly joining: readonly JoinRequest[];
}

export interface ConnectAccess {
  readonly tunnel: boolean;
  readonly publish: boolean;
  readonly holdWebhooks?: boolean;
  /** The user agreed to the download of the tunnel program, see `tunnel_program_missing`. */
  readonly download?: boolean;
}

/**
 * Reasons of a refusal: `not_set_up`, `signed_out`, `service` (it did not
 * answer or refused), `tunnel_limit`, `tunnel_program_missing`, `tunnel_program_unsupported`, `tunnel_program_failed`,
 * `not_linked`, and `kept_by_service`: off here, but the service still lists this computer.
 * The email sign-in adds `no_account`, `wrong_code`, `code_ended`, `more_steps` (the account needs a step that is not possible here)
 * and `email_sign_in` (sign in by email first). A connection to a computer adds `other_account`, `computer_offline`, `already_linked`,
 * `link_stays` (the sign-in ended during the connection, and a new link can still be there), `not_ended_there` (it is removed here, but the other
 * computer did not hear of it) and the reasons of `LinkProblem`.
 */
export interface ConnectApi {
  watch(onChange: (state: ConnectState) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** Asks the sign-in host for a code. `ConnectState.signIn` follows it. */
  signIn(): Promise<void>;
  cancelSignIn(): Promise<void>;
  /** The link stays, as in T3. Turn it off first to end it. */
  signOut(): Promise<void>;
  /** Links, links again or unlinks until it fits. All off ends the link, also without a sign-in. */
  setAccess(access: ConnectAccess): Promise<void>;
  setLiveActivities(enabled: boolean): Promise<void>;
  /** Asks whether the address works from outside. The answer is in the state. */
  check(): Promise<void>;
  setDeviceApproval(required: boolean): Promise<void>;
  approveDevice(id: string): Promise<void>;
  revokeDevice(id: string): Promise<void>;
  /** `code` is the one that the user saw. Another key with the same id is refused with `changed`. */
  allowJoin(id: string, code: string): Promise<void>;
  rejectJoin(id: string): Promise<void>;
  sendEmailCode(email: string): Promise<void>;
  confirmEmailCode(code: string): Promise<void>;
  /** Links this computer with another one of the account, without a code from there. */
  connectComputer(environmentId: string, access: LinkAccess): Promise<ConnectedComputer>;
}

/** A message that a guest proposes. The agent gets it only when the user sends it. */
export interface GuestMessage {
  readonly id: string;
  readonly text: string;
  readonly submittedAt: string;
  /** Read one with `media.readAttachment`. */
  readonly files: ReadonlyArray<{ readonly id: string; readonly name: string; readonly mimeType: string }>;
}

export interface GuestLink {
  readonly id: string;
  /** Null: nobody opened the link yet. */
  readonly guestName: string | null;
  /** T3 keeps a link after this time, but it no longer works. */
  readonly expiresAt: string;
  readonly waiting: readonly GuestMessage[];
}

export interface GuestLinkState {
  /** T3's own switch, off by default. */
  readonly enabled: boolean;
  readonly link: GuestLink | null;
}

export interface GuestLinkOverview {
  readonly enabled: boolean;
  readonly links: ReadonlyArray<{ readonly chatId: string; readonly id: string; readonly title: string; readonly guestName: string | null; readonly expiresAt: string | null }>;
}

export interface GuestLinksApi {
  overview(): Promise<GuestLinkOverview>;
  /** Off ends every guest link. */
  setEnabled(enabled: boolean): Promise<void>;
  watch(chatId: string, onChange: (state: GuestLinkState) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /**
   * The address holds the only key of the guest: T3 gives it once. A new link ends the old one.
   * Reasons of a refusal: `disabled`, `connect_unavailable`, `thread_unavailable`, `read_failed`, `changed`.
   */
  create(chatId: string): Promise<{ readonly url: string }>;
  close(chatId: string, linkId: string): Promise<void>;
  /** The message waits behind the running turn, as in T3. */
  send(chatId: string, messageId: string): Promise<void>;
  dismiss(chatId: string, messageId: string): Promise<void>;
}

export type WorkflowRunState = "running" | "waiting" | "paused" | "completed" | "stopped" | "skipped" | "cancelled";

/** One run of a workflow. It is not an optimization run. */
export interface WorkflowRunInfo {
  readonly id: string;
  readonly title: string;
  readonly workflow: string;
  readonly status: WorkflowRunState;
  /** Why it is paused, or why it ended early. */
  readonly detail: string | undefined;
  /** Markdown. A list has only its first line. */
  readonly result: string | undefined;
  /** The workflow has a new version, so this run cannot go on. */
  readonly retired: boolean;
  /** The step it is at now. */
  readonly step: string | undefined;
  readonly stepsDone: number;
  /** The version of the workflow that this run follows. */
  readonly version: number;
  /** The run that started this one, and the step of that run. */
  readonly parentId?: string | undefined;
  readonly parentStep?: string | undefined;
  readonly startedAt: string;
  readonly updatedAt: string;
  readonly endedAt: string | undefined;
}

export interface WorkflowStepInfo {
  readonly name: string;
  readonly kind: "step" | "wait" | "agent" | "ask" | "sleep" | "queue";
  readonly status: "running" | "completed" | "failed";
  readonly attempts: number;
  readonly detail?: string | undefined;
  /** Markdown. */
  readonly output: string | undefined;
  /** The chat of the agent. The account is absent when the chat is gone. */
  readonly agent?: { readonly chatId: string; readonly account: string | undefined };
  /** Runs before this one in the queue. */
  readonly ahead: number | undefined;
  readonly wakesAt?: string | undefined;
  readonly startedAt: string;
  readonly endedAt: string | undefined;
}

export interface WorkflowQuestionInfo {
  readonly runId: string;
  /** The name of the step that asks. */
  readonly name: string;
  readonly title: string;
  /** Markdown. */
  readonly body?: string | undefined;
  readonly choices: ReadonlyArray<{ readonly value: string; readonly description: string | undefined; readonly needsReason: boolean }>;
  readonly askedAt: string;
  /** The chat whose work the question is about. */
  readonly chatId?: string | undefined;
  readonly answer?: { readonly value: string; readonly reason: string | undefined; readonly at: string };
}

export interface WorkflowLinkInfo {
  readonly kind: "pull-request" | "issue" | "page";
  readonly title: string;
  readonly url: string;
}

export interface WorkflowInfo {
  readonly name: string;
  readonly version: number;
  /** When it starts, for example "every 1h". None means by request. */
  readonly triggers: readonly string[];
}

export interface WorkflowList {
  readonly runs: readonly WorkflowRunInfo[];
  /** Only the open questions. */
  readonly questions: readonly WorkflowQuestionInfo[];
  readonly workflows: readonly WorkflowInfo[];
  /** A new number means that a workflow file changed. Read `files` again. */
  readonly filesRevision: number;
}

export interface WorkflowProblem {
  readonly message: string;
  readonly line: number | undefined;
}

export interface ChatWorkflowAgentInfo {
  readonly name: string;
  readonly state: "queued" | "running" | "completed" | "failed" | "stopped";
  /** The `index` of its phase. */
  readonly phase: number | null;
  /** The chat of this agent, when it has one. */
  readonly chatId: string | null;
  readonly startedAt: string | null;
  readonly completedAt: string | null;
  /** The answer comes from an earlier run. The agent did not work again. */
  readonly cached: boolean;
  /** The start of its answer, or of its task while it works. */
  readonly detail: string | undefined;
}

/** A workflow that the Claude CLI runs inside one chat. It has no file here and no run of its own. */
export interface ChatWorkflowInfo {
  /** The id for `turns.stopSubagent` and `chatScript`. */
  readonly id: string;
  readonly name: string | undefined;
  readonly running: boolean;
  readonly failed: boolean;
  /** It ended before its end, because the user or the CLI stopped it. */
  readonly stopped: boolean;
  readonly startedAt: string | null;
  readonly completedAt: string | null;
  /** The phases that have an agent, in their order. */
  readonly phases: ReadonlyArray<{ readonly index: number; readonly title: string | undefined }>;
  readonly agents: readonly ChatWorkflowAgentInfo[];
  readonly hasScript: boolean;
}

export interface WorkflowsApi {
  /** Reads the switch, or sets it. The engine runs no workflow until it is on. */
  enabled(on?: boolean): Promise<boolean>;
  /** The full list after each change. Empty while workflows are off. */
  watch(onChange: (list: WorkflowList) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** How many questions and paused runs wait for the user. */
  watchCount(onChange: (count: number) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  run(runId: string): Promise<{
    readonly run: WorkflowRunInfo;
    readonly steps: readonly WorkflowStepInfo[];
    readonly links: readonly WorkflowLinkInfo[];
    /** Answered ones too. */
    readonly questions: readonly WorkflowQuestionInfo[];
    /** The runs that this run started. */
    readonly children: readonly WorkflowRunInfo[];
    /** The run that started this one. */
    readonly parent?: { readonly id: string; readonly title: string } | undefined;
  }>;
  /** The run whose agent works in this chat, or the newest run about this chat. */
  runOfChat(chatId: string): Promise<string | null>;
  /** The runs about an issue or a pull request at this address, newest first, with their open questions. `issue` is the id of the issue. */
  about(url: string, issue?: string): Promise<{ readonly runs: readonly WorkflowRunInfo[]; readonly questions: readonly WorkflowQuestionInfo[] }>;
  answer(runId: string, name: string, choice: string, reason?: string): Promise<void>;
  /** Runs the failed step of a paused run again. */
  resume(runId: string): Promise<void>;
  cancel(runId: string): Promise<void>;
  /** Starts a run now and gives its id. `input` is a JSON object. `refused` with reason `input`: the workflow does not take it. */
  start(name: string, input?: string): Promise<string>;
  /** Reads how many skipped runs of each workflow stay, or sets it (0 to 10000). Older ones are deleted. */
  skippedKept(count?: number): Promise<number>;
  /** The workflows that the Claude CLI ran in this chat, newest first. */
  ofChat(chatId: string): Promise<readonly ChatWorkflowInfo[]>;
  /** The script of one of them. `truncated`: only its first part. */
  chatScript(chatId: string, workflowId: string): Promise<{ readonly source: string; readonly truncated: boolean }>;
  files(): Promise<{
    readonly directory: string;
    /** The text of a new file. */
    readonly template: string;
    readonly files: ReadonlyArray<{
      readonly name: string;
      readonly source: string;
      /** The names of the workflows in it. */
      readonly workflows: readonly string[];
      readonly problems: readonly WorkflowProblem[];
    }>;
  }>;
  /** `saved` is false when the file did not change on disk. */
  saveFile(name: string, source: string): Promise<{ readonly saved: boolean; readonly problems: readonly WorkflowProblem[] }>;
  deleteFile(name: string): Promise<{ readonly saved: boolean; readonly problems: readonly WorkflowProblem[] }>;
}

/** Why a chat cannot go to a computer, or why its move failed. `unknown`: T3 gives a reason that Skynet has no words for. */
export type HandoffFailure =
  | "offline"
  | "old_app"
  | "not_linked"
  | "read_only"
  | "not_git"
  | "no_repository"
  | "conflicts"
  | "too_large"
  | "lfs"
  | "submodule"
  | "folder_taken"
  | "unknown";

/** One place that a chat can go to. A computer that has the repository in two projects is there twice. */
export interface HandoffComputer {
  readonly environmentId: string;
  readonly projectId: string | null;
  readonly name: string;
  readonly block: HandoffFailure | null;
}

export interface HandoffCode {
  readonly branch: string | null;
  /** Null when Git does not know it. */
  readonly commitsNotPushed: number | null;
  readonly filesNotCommitted: number;
}

export interface HandoffOptions {
  readonly computers: readonly HandoffComputer[];
  readonly messages: number;
  /** Null for a chat without a repository, and when Git does not answer. */
  readonly code: HandoffCode | null;
  /** The agent works now, so the move starts after its answer. */
  readonly waits: boolean;
}

export type HandoffState =
  | { readonly phase: "waiting"; readonly computer: string }
  | { readonly phase: "moving"; readonly computer: string; readonly startedAt: number }
  | { readonly phase: "moved"; readonly computer: string }
  | { readonly phase: "failed"; readonly computer: string; readonly reason: HandoffFailure };

/**
 * `start` and `go` begin the move when the chat is free, and `start` also throws when T3 does not take an agent's request.
 * `hold` only looks. `end` fails a move that is held for too long.
 */
export type HandoffStep = "start" | "go" | "hold" | "end";

export interface HandoffApi {
  /** True when the engine is linked to at least one other computer. */
  linked(): Promise<boolean>;
  options(chatId: string): Promise<HandoffOptions>;
  /**
   * Makes the move wait. It begins only in `proceed`. `watch` tells how it ends. A move that waits is forgotten when the engine stops.
   * `requestId` is the agent's request that this accepts.
   */
  start(chatId: string, environmentId: string, projectId?: string, requestId?: string): Promise<void>;
  /** The same move again, after it failed. */
  retry(chatId: string): Promise<void>;
  /**
   * The chat leaves with the permission mode that it has then, so the caller first checks that mode, and no move begins without it.
   * `busy`: ask again, the chat works or moves. `held`: the chat is free and waits for a `go`, or T3 does not tell whether the agent's request is still open. `over`: nothing waits.
   * With `start`, a refusal of an agent's request has a `HandoffFailure` in `reason`.
   */
  proceed(chatId: string, step: HandoffStep): Promise<"busy" | "held" | "over">;
  /** Keeps a chat here that waits for its move, or takes the message of a failed move away. */
  cancel(chatId: string): Promise<void>;
  /** Null: the chat has no move. */
  watch(chatId: string, onChange: (state: HandoffState | null) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** The most that the chat may do here, because it came from another computer. Null: no limit. */
  limit(chatId: string): Promise<LinkAccess | null>;
  /** Ends the limit. */
  adopt(chatId: string): Promise<void>;
}

/** `reason` of an error of `movedChat.watch`. */
export type MovedChatProblem = "offline" | "not_linked" | "gone" | "old_app";

/**
 * `reason` of an error about a chat on a linked computer. `import_unfinished`: the chat can still have the full access that
 * its import gives it. `no_project` and `no_worktree`: that computer does not have the folder that a task names.
 */
export type LinkedChatProblem = MovedChatProblem | "needs_full_access" | "no_computer" | "import_unfinished" | "no_project" | "no_worktree";

/** `reason` of an error of `openPort`. `tunnel_off`: that computer does not let others open its servers. */
export type OpenPortProblem = LinkedChatProblem | "tunnel_off" | "no_port" | "closed";

/** A server that the agent or a terminal of a chat runs on the other computer. */
export interface ServerThere {
  readonly port: number;
  readonly name: string | null;
  /** The port of this computer that leads to it now. */
  readonly localPort: number | null;
}

/** A chat on another computer, as that computer has it now. `computer` is empty until its name is known. */
export interface MovedChatState {
  readonly title: string;
  readonly computer: string;
  readonly messages: readonly ChatMessage[];
  readonly hasEarlier: boolean;
  readonly working: boolean;
  /** The link lets this computer write in the chat. */
  readonly canAnswer: boolean;
  /** What the next message uses there. */
  readonly model: ModelChoice;
  readonly permissionMode: PermissionMode;
  readonly interactionMode: InteractionMode;
}

/** A file that the other computer stored, for `send`. */
export interface LinkedFile {
  readonly type: "file";
  readonly id: string;
  readonly name: string;
  readonly mimeType: string;
  readonly sizeBytes: number;
}

/** The pieces of one file have the same `uploadId` and go one after the other. `offset` is the place of `data` in the file. */
export interface LinkedFilePiece {
  readonly uploadId: string;
  readonly name: string;
  readonly mimeType: string;
  readonly sizeBytes: number;
  readonly offset: number;
  readonly data: Uint8Array;
}

/** Reads a chat on another computer: a chat that moved there, or a row of `computerLinks.chats`. All but reading needs a link with full access. */
export interface MovedChatApi {
  watch(chatId: string, onChange: (state: MovedChatState) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** The open `watch` of this chat then has the older messages too. */
  loadEarlier(chatId: string): Promise<void>;
  /** Writes a message there. It waits when the agent works. This and each call below fail with a `LinkedChatProblem` as `reason`. */
  send(chatId: string, input: Pick<SendInput, "messageId" | "text" | "attachments"> & { readonly uploads?: readonly LinkedFile[] }): Promise<void>;
  /**
   * Stores a file on that computer, so that `send` or `answerQuestion` can take it in `uploads`. A chat of this
   * computer stores it here, for `ApprovalsApi.answerQuestion`. T3 takes 2 GB in one file, and one call
   * cannot hold that. The last piece gives the stored file, and each piece before it gives `null`.
   */
  addFile(chatId: string, piece: LinkedFilePiece): Promise<LinkedFile | null>;
  /** Stops the work of the agent there. */
  stop(chatId: string): Promise<void>;
  /** Works as in `TurnsApi`, without a turn. */
  forceStop(chatId: string): Promise<ForceStopResult>;
  /** The CLIs and sign-ins of that computer. */
  choices(chatId: string): Promise<{ readonly clis: readonly CliInfo[]; readonly accounts: readonly AccountInfo[] }>;
  /** These three work as in `TurnsApi`, from the next message on. */
  setModel(chatId: string, model: ModelChoice): Promise<void>;
  setPermissionMode(chatId: string, mode: PermissionMode): Promise<void>;
  setInteractionMode(chatId: string, mode: InteractionMode): Promise<void>;
  servers(chatId: string): Promise<readonly ServerThere[]>;
  /**
   * The server there then answers here on `localhost`, until `closePort`, the end of the link or the end of the app.
   * Only the user of this computer reaches it. Fails with an `OpenPortProblem` as `reason`.
   */
  openPort(chatId: string, port: number): Promise<{ readonly localPort: number }>;
  closePort(chatId: string, port: number): Promise<void>;
  /** These three work as in `ApprovalsApi`. */
  answerApproval(chatId: string, answer: ApprovalAnswer): Promise<void>;
  answerQuestion(chatId: string, answer: QuestionAnswer): Promise<void>;
  dismissQuestion(chatId: string, requestId: string): Promise<void>;
}

/**
 * The user's answers to an `agent_request` of the chat. Each one gives the state after it. An answer that T3 does not
 * take fails with T3's own `reason`, for example `already_answered` or `agent_stopped`. No error holds the secret.
 */
export interface RequestsApi {
  read(chatId: string, requestId: string): Promise<ChatStreamEvents["agent_request"]>;
  /** Field name to value. A request without fields has one value under "". */
  saveSecret(chatId: string, requestId: string, values: Readonly<Record<string, string>>): Promise<ChatStreamEvents["agent_request"]>;
  declineSecret(chatId: string, requestId: string): Promise<ChatStreamEvents["agent_request"]>;
  /** Puts a secret that the user typed in a private file of T3. The message names only the file. */
  storeSecret(chatId: string, value: string): Promise<{ readonly file: string }>;
  /** T3 reads the secret from the source. Only for a request without fields. */
  saveReference(chatId: string, requestId: string, reference: SecretReference): Promise<ChatStreamEvents["agent_request"]>;
  storeReference(chatId: string, reference: SecretReference): Promise<{ readonly file: string }>;
  /** The agent may use this linked computer. For a new one, first `computerLinks.connect` with the code from there. */
  useLinked(chatId: string, requestId: string, environmentId: string): Promise<ChatStreamEvents["agent_request"]>;
  declineLink(chatId: string, requestId: string): Promise<ChatStreamEvents["agent_request"]>;
  /** The yes is `handoff.start` with the id of the request. */
  declineHandoff(chatId: string, requestId: string): Promise<ChatStreamEvents["agent_request"]>;
  /**
   * Closes a report of the agent in T3's own store on this computer. It sends nothing: T3 sends a report only
   * with its usage data, and that is off. So after "send" the status is `cancelled`.
   */
  closeReport(chatId: string, requestId: string, answer: "send" | "decline"): Promise<ChatStreamEvents["agent_request"]>;
  /**
   * Asks the CLI of the chat to send a report WITH THE LOGS of the chat to the maker of the CLI. Only Codex can, to OpenAI.
   * `reason` of the error: `no_session`, `session_ended` (send a message first) or `not_supported`.
   */
  sendToMaker(chatId: string, reason?: string): Promise<{ readonly id: string }>;
}

/** Where a secret is in a source. Not the secret itself. */
export interface SecretReference {
  /** The id of a `SecretSource`. */
  readonly provider: string;
  /** For example "op://vault/item/field". */
  readonly reference: string;
}

/** One setting that reads its secret from a source. */
export interface SecretUse {
  readonly area: "cli" | "git" | "usage" | "textModel" | "devices" | "voice";
  readonly owner: string;
  readonly field: string;
}

export interface SecretSource {
  readonly id: string;
  readonly name: string;
  /** The 1Password account. Null: a kind that this engine does not know, so the user can only remove it. */
  readonly account: string | null;
  readonly uses: readonly SecretUse[];
}

export interface SecretSourcesApi {
  /**
   * `environmentFile`: the program `op` reads its token from this file when the engine starts, not from a setting.
   * `signIn`: what the file names. "both" does not work: `op` then uses only the Connect server.
   */
  list(): Promise<{ readonly sources: readonly SecretSource[]; readonly environmentFile: string | null; readonly signIn: "service-account" | "connect" | "both" | null }>;
  /** Without an id it is a new source. `invalid` has the name of the wrong field in `reason`; "taken": another source has this name. */
  save(source: { readonly id?: string; readonly name: string; readonly account: string }): Promise<void>;
  /** T3 also empties each setting in `uses`. */
  remove(sourceId: string): Promise<void>;
  /** Reads the secret one time and throws it away. `problem` is the text of T3; null: it works. */
  check(reference: SecretReference): Promise<{ readonly problem: string | null }>;
  /**
   * The secrets, for a CLI that Skynet starts itself. Only for the backend: a page must never reach this.
   * As in T3, each answer stays in memory, also a failed one. `fresh` asks the store again.
   */
  read(references: readonly SecretReference[], options?: { readonly fresh?: boolean }): Promise<readonly SecretValue[]>;
}

export interface SecretValue {
  /** Null: the store did not give it, or it is empty. */
  readonly value: string | null;
  /** The name of the source, or its id when the settings do not have it. */
  readonly source: string;
}

/** The one switch for the widgets: their settings section, its search row and the agent tools. */
export const HOME_WIDGETS_ON = true;

export type HomeWidgetTone = "primary" | "secondary" | "accent" | "success" | "warning" | "danger";

type HomeWidgetLine =
  | { readonly type: "text"; readonly text: string; readonly style?: "title" | "body" | "caption" | "metric"; readonly tone?: HomeWidgetTone }
  | { readonly type: "gauge"; readonly label: string; readonly value: number; readonly valueText?: string; readonly tone?: HomeWidgetTone }
  | { readonly type: "button"; readonly label: string; readonly action: HomeWidgetAction; readonly tone?: HomeWidgetTone };

/** `prompt` goes to the chat of the widget. `task` starts a scheduled task of this computer. */
export type HomeWidgetAction =
  | { readonly type: "url"; readonly url: string }
  | { readonly type: "prompt"; readonly text: string }
  | { readonly type: "task"; readonly taskId: string };

export type HomeWidgetElement =
  | HomeWidgetLine
  | {
      readonly type: "list";
      readonly items: ReadonlyArray<{ readonly text: string; readonly detail?: string; readonly done?: boolean }>;
      /** The user can check the items off. */
      readonly toggleable?: boolean;
    }
  | { readonly type: "row"; readonly items: readonly HomeWidgetLine[] }
  | { readonly type: "counter"; readonly label: string; readonly value: number; readonly step?: number; readonly tone?: HomeWidgetTone };

/** One tap, as an absolute value. It names what it was made on, so it does nothing after an agent moved or renamed that. */
export type HomeWidgetEdit =
  | { readonly type: "item"; readonly element: number; readonly item: number; readonly text: string; readonly done: boolean }
  | { readonly type: "counter"; readonly element: number; readonly label: string; readonly value: number };

/** not_written: the agent ended its answer and wrote no widget. */
export type HomeWidgetFailure = "not_written" | "agent_failed" | "stopped";

export interface HomeWidget {
  readonly id: string;
  readonly title: string;
  readonly elements: readonly HomeWidgetElement[];
  /** The chat that wrote it last. Null when the chat is gone. */
  readonly chat: { readonly id: string; readonly title: string } | null;
  readonly refreshedAt: string;
  readonly busy: "refreshing" | "changing" | null;
  /** Why the last request did not work. The widget keeps its data. */
  readonly failure: HomeWidgetFailure | null;
}

export interface HomeWidgetsState {
  readonly widgets: readonly HomeWidget[];
  /** Requests for a new widget that is not there yet. */
  readonly inWork: ReadonlyArray<{ readonly id: string; readonly request: string; readonly chatId: string; readonly failure: HomeWidgetFailure | null }>;
}

export interface HomeWidgetRequest {
  readonly kind: "new" | "changing" | "refreshing";
  /** The chat that does the work. It can start after this call. */
  readonly chatId: string;
  readonly request: string;
  readonly widgetId?: string;
}

export interface HomeWidgetsApi {
  watch(onChange: (state: HomeWidgetsState) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** Remembers what the user asked for. Call it before the chat starts. Returns the id for `dismiss`. */
  track(request: HomeWidgetRequest): Promise<string>;
  /** Sends the text to a chat that is there already. Fails with `not_found` when the chat is gone. */
  refresh(widgetId: string, chatId: string, text: string): Promise<void>;
  /** Sends the message of a button to the chat of the widget. Fails with `not_found` when the chat is gone. */
  ask(chatId: string, text: string): Promise<void>;
  /** False: the widget does not have that item or counter any more. */
  edit(widgetId: string, edit: HomeWidgetEdit): Promise<boolean>;
  dismiss(requestId: string): Promise<void>;
  remove(widgetId: string): Promise<void>;
}

export interface ScheduleFilter {
  /** Starts with `body`, `headers` or `query`, like `body.action`. */
  readonly path: string;
  readonly op: "equals" | "notEquals" | "startsWith" | "in" | "exists";
  /** One text, a list for `in`, and nothing for `exists`. */
  readonly value?: string | readonly string[];
}

export interface ScheduleDedupe {
  readonly replayKey?: string | undefined;
  readonly coalesceKey?: string | undefined;
  readonly coalesceWindowSeconds?: number | undefined;
}

export interface ScheduleSignature {
  readonly header: string;
  readonly encoding: "hex" | "base64";
  readonly prefix: string;
}

export type ScheduleRuleInfo =
  | { readonly type: "interval"; readonly everyMs: number }
  /** Sunday is 0. The time is in the time zone of the computer. */
  | { readonly type: "fixed_time"; readonly time: string; readonly weekdays: readonly number[] }
  | { readonly type: "once"; readonly at: string }
  | {
      readonly type: "webhook";
      readonly signature: ScheduleSignature | null;
      readonly maxAgeMinutes: number | null;
      readonly dedupe: ScheduleDedupe;
      readonly filters: readonly ScheduleFilter[];
    };

/** Without `dedupe` or `filters` the stored ones stay. Without `secret` the stored secret stays. */
export type ScheduleRuleInput =
  | Exclude<ScheduleRuleInfo, { readonly type: "webhook" }>
  | {
      readonly type: "webhook";
      readonly signature: (ScheduleSignature & { readonly secret?: string }) | null;
      readonly maxAgeMinutes: number | null;
      readonly dedupe?: ScheduleDedupe;
      readonly filters?: readonly ScheduleFilter[];
    };

/** An agent can set `branch`, `repositories` and `discoveredOptional`. A save must send them back. */
export type ScheduleWorkspace = { readonly branch?: string | undefined } & (
  | { readonly type: "root" }
  | { readonly type: "existing_worktree"; readonly worktreePath: string }
  | {
      readonly type: "worktree";
      readonly baseRef: string;
      readonly startFromOrigin?: boolean | undefined;
      readonly repositories?: ReadonlyArray<{ readonly path: string }> | undefined;
      readonly discoveredOptional?: boolean | undefined;
    }
);

/** A new chat for each run, one chat that goes on, or one chat with a new agent session for each run. */
export type ScheduleDestination = "new_thread" | "continue" | "fresh_session";

interface ScheduleBase {
  readonly title: string;
  readonly prompt: string;
  readonly enabled: boolean;
  readonly folder: string;
  /** The chat that the runs go to. Null: a new chat for each run, or no run made the chat yet. */
  readonly chatId: string | null;
  readonly destination: ScheduleDestination;
  /** `auto` joins the turn that runs. Only `continue` uses it. */
  readonly sendMode: "queue" | "auto";
  readonly workspace: ScheduleWorkspace;
  readonly model: ModelChoice;
  readonly permissionMode: PermissionMode;
  readonly interactionMode: InteractionMode;
  /** A shell command before each run. The run starts only if the command ends with 0. */
  readonly gateScript: string | null;
}

export interface ScheduledTaskInfo extends ScheduleBase {
  readonly id: string;
  readonly rule: ScheduleRuleInfo;
  readonly nextRunAt: string | null;
  readonly lastRunAt: string | null;
  readonly lastRunStatus: "never" | "queued" | "running" | "succeeded" | "failed";
  readonly lastRunError: string | null;
  /** The chat whose agent made it. Null when the user made it. */
  readonly createdInChatId: string | null;
  /** Only for a webhook. The address works from outside only when it is `public`, which needs T3 Connect. */
  readonly webhook: { readonly url: string; readonly public: boolean; readonly hasSecret: boolean } | null;
  /** A rule of the organisation stops it. */
  readonly blocked: boolean;
}

export interface ScheduledTaskInput extends ScheduleBase {
  /** Without an id this makes a new task. */
  readonly id?: string;
  readonly rule: ScheduleRuleInput;
}

export interface ScheduledTaskList {
  readonly tasks: readonly ScheduledTaskInfo[];
  readonly timeZone: string | null;
}

export type WebhookDeliveryOutcome =
  | "accepted"
  | "dispatch_failed"
  | "duplicate"
  | "coalesced"
  | "rejected_signature"
  | "disabled"
  | "rate_limited"
  | "expired"
  | "filtered"
  | "other";

export interface WebhookDeliveryInfo {
  readonly id: string;
  readonly receivedAt: string;
  readonly method: string;
  readonly outcome: WebhookDeliveryOutcome;
  readonly signatureVerified: boolean;
  /** The run starts when the time window of the coalesce key ends. */
  readonly waits: boolean;
  /** Placeholders of the prompt that the request had no value for. */
  readonly missingFields: readonly string[];
  readonly error: string | null;
}

export interface WebhookDeliveryDetail extends WebhookDeliveryInfo {
  readonly query: string;
  readonly headers: Readonly<Record<string, string>>;
  readonly body: string;
  readonly bodyTruncated: boolean;
  /** The text that the agent got. Null when no run started. */
  readonly prompt: string | null;
}

export interface SchedulesApi {
  /** The full list after each change. */
  watch(onChange: (list: ScheduledTaskList) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  save(input: ScheduledTaskInput): Promise<ScheduledTaskInfo>;
  setEnabled(taskId: string, enabled: boolean): Promise<void>;
  /** Not for a webhook: only a request starts that one. */
  runNow(taskId: string): Promise<void>;
  remove(taskId: string): Promise<void>;
  /** The old address stops at once. */
  rotateWebhook(taskId: string): Promise<ScheduledTaskInfo>;
  /** The last requests to a webhook, newest first. */
  deliveries(taskId: string): Promise<readonly WebhookDeliveryInfo[]>;
  delivery(taskId: string, deliveryId: string): Promise<WebhookDeliveryDetail>;
}

/** What a scheduled task on a linked computer can use. */
export interface LinkedScheduleChoices {
  readonly clis: Awaited<ReturnType<ModelsApi["listClis"]>>;
  readonly accounts: Awaited<ReturnType<ProvidersApi["list"]>>;
  /** The folders of its projects. */
  readonly folders: readonly string[];
  readonly chats: ReadonlyArray<Pick<ChatSummary, "id" | "title" | "folder" | "model">>;
}

/**
 * The scheduled tasks of a linked computer. Each method is the one of `SchedulesApi` with the computer first.
 * The ids of chats are those of `computerLinks.chats`. An error about the link has a `LinkedChatProblem` as its `reason`.
 */
export interface LinkedSchedulesApi {
  /** It ends with an error when the link breaks. */
  watch(environmentId: string, onChange: (list: ScheduledTaskList) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** The folder must be one of `choices`. */
  save(environmentId: string, input: ScheduledTaskInput): Promise<ScheduledTaskInfo>;
  setEnabled(environmentId: string, taskId: string, enabled: boolean): Promise<void>;
  runNow(environmentId: string, taskId: string): Promise<void>;
  remove(environmentId: string, taskId: string): Promise<void>;
  rotateWebhook(environmentId: string, taskId: string): Promise<ScheduledTaskInfo>;
  deliveries(environmentId: string, taskId: string): Promise<readonly WebhookDeliveryInfo[]>;
  delivery(environmentId: string, taskId: string, deliveryId: string): Promise<WebhookDeliveryDetail>;
  choices(environmentId: string): Promise<LinkedScheduleChoices>;
  branches(environmentId: string, folder: string): ReturnType<WorktreesApi["listRefs"]>;
}

/** The old CLI sessions of a linked computer. Each method is the one of `ImportApi` with the computer first. */
export interface LinkedImportApi {
  scan(environmentId: string): ReturnType<ImportApi["scan"]>;
  import(environmentId: string, sessionIds: readonly string[]): ReturnType<ImportApi["import"]>;
}

/** A server that runs on this computer, for example the page of a project that is in work. */
export interface LocalServer {
  readonly host: string;
  readonly port: number;
  readonly url: string;
  readonly name: string | null;
  /** Null: the engine cannot stop it. */
  readonly pid: number | null;
  /** The chat whose agent or terminal started it. */
  readonly chatId?: string;
}

export interface BrowserAccess {
  /** The general choice. */
  readonly on: boolean;
  /** The folder's own choice. Null: it follows the general one. */
  readonly folder: boolean | null;
}

export interface BrowserProfile {
  readonly id: string;
  readonly name: string;
  readonly kind: "persistent" | "incognito";
}

export interface BrowserReport {
  readonly profiles: readonly BrowserProfile[];
  readonly defaultProfileId: string;
  /** Pictures a second in a recording. */
  readonly recordingFrameRate: 30 | 60;
  /** Where a page opens that an agent or a terminal opens with `t3 browser open`. */
  readonly linkTarget: "system" | "app";
}

export interface BrowserPageSize {
  readonly width: number;
  readonly height: number;
}

type BrowserColorScheme = "system" | "light" | "dark";

/** A page of the engine's own browser. It belongs to a chat, and the agent of that chat can use it too. */
export interface BrowserPage {
  readonly id: string;
  readonly url: string;
  readonly title: string;
  readonly state: "empty" | "loading" | "ready" | "failed";
  /** Why the page did not load. */
  readonly problem?: string;
  readonly canGoBack: boolean;
  readonly canGoForward: boolean;
  /** Null: the page has the size of the place that shows it. */
  readonly size: BrowserPageSize | null;
  readonly colorScheme: BrowserColorScheme;
  readonly zoom: number;
  /** The page that opened this one. */
  readonly opener?: string;
}

/** All places are in pixels of the page. */
export type BrowserPageEvent =
  /** A JPEG in base64. Answer each one with `seen`, also an empty one: the next picture waits for it. */
  | { readonly type: "frame"; readonly id: number; readonly data: string }
  | { readonly type: "viewport"; readonly width: number; readonly height: number }
  | {
      readonly type: "control";
      readonly canOperate: boolean;
      readonly controller: "agent" | "you" | "another-viewer" | "unclaimed";
      readonly dialog: {
        readonly dialogId: string;
        readonly type: string;
        readonly message: string;
        readonly defaultValue?: string;
        /** The site asks for a name and a password. */
        readonly authChallengeId?: string;
      } | null;
    }
  /** The page put this text on the clipboard. */
  | { readonly type: "clipboard"; readonly text: string }
  | { readonly type: "download"; readonly id: string; readonly fileName: string; readonly sizeBytes: number }
  | { readonly type: "fileChooser"; readonly id: string; readonly multiple: boolean; readonly accept: string }
  | { readonly type: "fileChooserClosed"; readonly id: string }
  | {
      readonly type: "selectMenu";
      readonly id: string;
      readonly options: ReadonlyArray<{ readonly label: string; readonly disabled: boolean }>;
      readonly selectedIndex: number;
      readonly x: number;
      readonly y: number;
      readonly width: number;
      readonly height: number;
    }
  | { readonly type: "selectMenuClosed"; readonly id: string }
  | { readonly type: "popup"; readonly tabId: string }
  /** Where the agent points. */
  | { readonly type: "pointer"; readonly phase: "move" | "click"; readonly x: number; readonly y: number; readonly sequence: number }
  | { readonly type: "probe"; readonly x: number; readonly y: number; readonly editable: boolean }
  /** The stream broke, and the engine tries again. */
  | { readonly type: "connecting" }
  /** Nothing comes after it. */
  | { readonly type: "ended"; readonly reason: "closed" | "disconnected" }
  | { readonly type: "ended"; readonly reason: "setup"; readonly need: "sandbox" | "libraries"; readonly command: string }
  /** Also while the engine downloads its browser: the message then says how far it is. */
  | { readonly type: "ended"; readonly reason: "unavailable"; readonly message: string };

/** `modifiers` is a sum: Alt 1, Ctrl 2, Meta 4, Shift 8. */
export type BrowserPageInput =
  | { readonly type: "seen"; readonly id: number }
  | { readonly type: "pause" | "resume" | "takeControl" | "releaseControl" | "stopLoading" }
  /** The largest picture that the reader needs. */
  | { readonly type: "frameSize"; readonly width: number; readonly height: number }
  | {
      readonly type: "dialog";
      readonly dialogId: string;
      readonly accept: boolean;
      readonly promptText?: string;
      readonly authChallengeId?: string;
      readonly username?: string;
      readonly password?: string;
    }
  | {
      readonly type: "mouse";
      readonly action: "move" | "down" | "up";
      readonly x: number;
      readonly y: number;
      readonly button: "left" | "middle" | "right" | "none";
      /** The buttons that are down, as a sum: left 1, right 2, middle 4. */
      readonly buttons: number;
      readonly clickCount: number;
      readonly modifiers: number;
    }
  | { readonly type: "wheel"; readonly x: number; readonly y: number; readonly deltaX: number; readonly deltaY: number; readonly modifiers: number }
  | { readonly type: "key"; readonly action: "down" | "up"; readonly key: string; readonly code: string; readonly keyCode?: number; readonly text?: string; readonly modifiers: number }
  | { readonly type: "text"; readonly text: string }
  /** The size of the place that shows the page. It works while the page has no size of its own. */
  | { readonly type: "resize"; readonly width: number; readonly height: number }
  | { readonly type: "navigate"; readonly url: string }
  | { readonly type: "history"; readonly delta: -1 | 1 }
  | { readonly type: "reload"; readonly ignoreCache?: boolean }
  /** Asks whether the place takes text. */
  | { readonly type: "probe"; readonly x: number; readonly y: number }
  | { readonly type: "selectMenu"; readonly id: string; readonly index: number };

export interface BrowserPageSession {
  reply(input: BrowserPageInput): Promise<void>;
  /** Stops looking. The page stays open. */
  detach(): void;
}

export interface BrowserApi {
  watchServers(onChange: (servers: readonly LocalServer[]) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** Fails with `refused` when the server runs together with an agent or a shell, and with `not_found` when it ended. */
  stopServer(pid: number, port: number): Promise<void>;
  /** Whether agents may use the browser. A change works from the next start of an agent. */
  agentAccess(folder?: string): Promise<BrowserAccess>;
  /** With a folder: its own choice, and `null` removes it. Without a folder: the general choice. */
  setAgentAccess(change: { readonly on: boolean | null; readonly folder?: string }): Promise<BrowserAccess>;
  /** The user's browser settings that the tabs of an agent follow. Send them at each start of the app and after each change. */
  report(settings: BrowserReport): Promise<void>;
  /** Deletes what the pages of a profile stored. */
  clearProfile(profileId: string): Promise<void>;
  /** The pages of the engine's own browser in a chat. It is for a client without the desktop app. */
  watchPages(chatId: string, onChange: (pages: readonly BrowserPage[]) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /** Starts nothing yet. The first `openView` starts the browser, and T3 downloads it (about 120 MB) when it is not there. */
  openPage(input: { readonly chatId: string; readonly url?: string; readonly size?: BrowserPageSize | null; readonly colorScheme?: BrowserColorScheme; readonly zoom?: number }): Promise<BrowserPage>;
  closePage(chatId: string, pageId: string): Promise<void>;
  /** Null: the page follows the place that shows it. */
  resizePage(chatId: string, pageId: string, size: BrowserPageSize | null): Promise<BrowserPage>;
  adjustPage(chatId: string, pageId: string, change: { readonly colorScheme?: BrowserColorScheme; readonly zoom?: number; readonly hardReload?: boolean; readonly clear?: "cookies" | "cache" }): Promise<BrowserPage>;
  /** Shows a page. `width` and `height` are the largest picture that the reader needs. */
  openView(input: { readonly chatId: string; readonly pageId: string; readonly width: number; readonly height: number }, onEvent: (event: BrowserPageEvent) => void): Promise<BrowserPageSession>;
  readDownload(chatId: string, pageId: string, downloadId: string): Promise<MediaFile>;
  /** Answers a page that asks for files. No files: the user picked none. */
  sendFiles(input: { readonly chatId: string; readonly pageId: string; readonly chooserId: string; readonly attachments: readonly Attachment[] }): Promise<void>;
}

export interface LocalChat {
  readonly threads: ThreadsApi;
  readonly stream: StreamApi;
  readonly turns: TurnsApi;
  readonly approvals: ApprovalsApi;
  readonly checkpoints: CheckpointsApi;
  readonly worktrees: WorktreesApi;
  readonly chatSettings: ChatSettingsApi;
  readonly textGeneration: TextGenerationApi;
  readonly projectRules: ProjectRulesApi;
  readonly keybindings: KeybindingsApi;
  readonly keepAwake: KeepAwakeApi;
  readonly voiceWords: VoiceWordsApi;
  readonly speech: SpeechApi;
  readonly readAloud: ReadAloudApi;
  readonly agentTheme: AgentThemeApi;
  readonly organise: OrganiseApi;
  readonly skills: SkillsApi;
  readonly slashCommands: SlashCommandsApi;
  readonly models: ModelsApi;
  readonly projects: ProjectsApi;
  readonly providers: ProvidersApi;
  readonly usage: UsageApi;
  readonly usageSources: UsageSourcesApi;
  readonly suggestions: SuggestionsApi;
  readonly terminal: TerminalApi;
  readonly toolRelay: ToolRelayApi;
  readonly mcp: McpApi;
  readonly mcpScope: McpScopeApi;
  readonly import: ImportApi;
  readonly handoff: HandoffApi;
  readonly movedChat: MovedChatApi;
  readonly requests: RequestsApi;
  readonly secretSources: SecretSourcesApi;
  readonly homeWidgets: HomeWidgetsApi;
  readonly browser: BrowserApi;
  readonly storage: StorageApi;
  readonly managedPolicy: ManagedPolicyApi;
  readonly changes: ChangesApi;
  readonly git: GitApi;
  readonly pullRequests: PullRequestsApi;
  readonly pullReviews: PullReviewsApi;
  readonly reviewGuides: ReviewGuidesApi;
  readonly sourceControl: SourceControlApi;
  readonly issues: IssuesApi;
  readonly issueTrackers: IssueTrackersApi;
  readonly files: FilesApi;
  readonly media: MediaApi;
  readonly visuals: VisualsApi;
  readonly devices: DevicesApi;
  readonly deviceTools: DeviceToolsApi;
  readonly deviceHosts: DeviceHostsApi;
  readonly phoneAccess: PhoneAccessApi;
  readonly computerLinks: ComputerLinksApi;
  readonly projectCopies: ProjectCopiesApi;
  readonly editors: EditorsApi;
  readonly triage: TriageApi;
  readonly sshComputers: SshComputersApi;
  readonly outsideApps: OutsideAppsApi;
  readonly connect: ConnectApi;
  readonly guestLinks: GuestLinksApi;
  readonly diagnostics: DiagnosticsApi;
  readonly traceServer: TraceServerApi;
  readonly wrapped: WrappedApi;
  readonly workflows: WorkflowsApi;
  readonly schedules: SchedulesApi;
  readonly linkedSchedules: LinkedSchedulesApi;
  readonly linkedImport: LinkedImportApi;
  readonly connectionState: ConnectionState;
  onConnectionState(listener: (state: ConnectionState) => void): Unsubscribe;
  close(): Promise<void>;
}
