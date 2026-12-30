/** The public interface of the adapter. It has no T3 types, so a T3 update cannot change it. */
import type { ChatStreamFrame } from "./chat-stream.ts";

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
  | { readonly type: "new-worktree"; readonly baseRef: string; readonly branch?: string; readonly fromOrigin?: boolean }
  | { readonly type: "existing-worktree"; readonly path: string; readonly branch?: string };

export type ChatStatus = "idle" | "starting" | "running" | "waiting" | "queued" | "failed";

export interface ChatSummary {
  readonly id: string;
  readonly folder: string;
  readonly title: string;
  readonly status: ChatStatus;
  readonly model: ModelChoice;
  readonly permissionMode: PermissionMode;
  readonly interactionMode: InteractionMode;
  readonly branch: string | null;
  readonly worktreePath: string | null;
  readonly archived: boolean;
  readonly pinned: boolean;
  readonly done: boolean;
  /** The ISO time when a snoozed chat comes back. Null when it is not snoozed, and when it needs the user before that time. */
  readonly wakesAt: string | null;
  readonly group: string | null;
  readonly tags: readonly string[];
  readonly needsAnswer: boolean;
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

export type Attachment = {
  readonly name: string;
  readonly mimeType: string;
  readonly data: Uint8Array;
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
}

/** The whole visible chat, built from T3's stored state. The UI can draw it without any past event. */
export interface ChatSnapshot {
  readonly chat: ChatSummary;
  /** The CLI's own id of the session, which its resume command takes. `null` before the first turn. */
  readonly nativeSessionId: string | null;
  readonly messages: readonly ChatMessage[];
  readonly activeTurnId: string | null;
  readonly queued: ReadonlyArray<{ readonly turnId: string; readonly text: string; readonly held: boolean }>;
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

export interface ThreadsApi {
  list(): Promise<readonly ChatSummary[]>;
  /** Calls back with the full list now and after each change. */
  watch(onChange: (chats: readonly ChatSummary[]) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  create(input: CreateChatInput): Promise<ChatSummary>;
  get(chatId: string): Promise<ChatSnapshot>;
  loadEarlier(chatId: string): Promise<ChatSnapshot>;
  rename(chatId: string, title: string): Promise<void>;
  /** Lets a CLI write the title again, and gives the title that the chat then has. */
  regenerateTitle(chatId: string): Promise<string>;
  setArchived(chatId: string, archived: boolean): Promise<void>;
  setPinned(chatId: string, pinned: boolean): Promise<void>;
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
  /** Gives what a side chat found to its parent. The parent's CLI gets it with the parent's next message. */
  mergeBack(chatId: string): Promise<void>;
  /** Deletes a side chat that got no message. One with a message stays, also when the message comes at the same time. */
  dropUnused(chatId: string): Promise<void>;
  search(query: string): Promise<ReadonlyArray<{ readonly chatId: string; readonly snippet: string }>>;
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
  resumeQueue(chatId: string): Promise<void>;
  cancelQueued(chatId: string, turnId: string): Promise<void>;
  editQueued(chatId: string, turnId: string, text: string): Promise<void>;
  /** A waiting message joins the running turn now, as `steer` does. */
  promoteQueued(chatId: string, turnId: string): Promise<void>;
  /** Puts a waiting message before another one, or at the end. */
  reorderQueued(chatId: string, turnId: string, beforeTurnId?: string | null): Promise<void>;
  setModel(chatId: string, model: ModelChoice): Promise<void>;
  setPermissionMode(chatId: string, mode: PermissionMode): Promise<void>;
  setInteractionMode(chatId: string, mode: InteractionMode): Promise<void>;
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
  /** Progress of a worktree that `threads.create` started. */
  watchSetup(chatId: string, onChange: (state: { readonly phase: string; readonly error: string | null }) => void, onError?: (error: LocalChatError) => void): Unsubscribe;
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
  readonly models: readonly ModelInfo[];
}

export interface ChatSettings {
  /** The mode of a chat that names none: an imported session, or a chat that an agent starts. */
  readonly permissionMode: PermissionMode;
  /** When T3 compacts an idle Claude chat: before its next message, before the prompt cache ends, or never. */
  readonly idleCompaction: "onReturn" | "beforeCacheExpires" | "off";
  /** Whether a CLI compacts a chat beside the turn, without a wait. */
  readonly backgroundCompaction: boolean;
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
  /** At most eight. */
  readonly snoozeChoices: readonly SnoozeChoice[];
}

export interface OrganiseApi {
  /** T3 refuses to end a chat that works, waits for an answer or has a queued message. */
  setDone(chatId: string, done: boolean): Promise<void>;
  /** Hides the chat until an ISO time. Without a time it comes back now. */
  snooze(chatId: string, until?: string): Promise<void>;
  /** Puts the chat into the group of this name, new or not. Without a name it leaves its group. */
  setGroup(chatId: string, name?: string): Promise<void>;
  setTag(chatId: string, tag: string, tagged: boolean): Promise<void>;
  settings(): Promise<ChatListSettings>;
  /** Changes the given settings only, and gives all of them back. */
  changeSettings(settings: Partial<ChatListSettings>): Promise<ChatListSettings>;
}

export interface TextGenerationApi {
  /** `choices`: the accounts and models that can write texts. T3 uses another ready account when the chosen one cannot. */
  get(): Promise<{
    readonly model: ModelChoice;
    readonly choices: ReadonlyArray<{ readonly account: string; readonly models: readonly string[] }>;
  }>;
  set(model: ModelChoice): Promise<void>;
}

export interface KeepAwakeApi {
  /** Whether T3 stops the computer from going to sleep while a chat works. */
  set(on: boolean): Promise<void>;
}

export interface SlashCommandsApi {
  /** The commands of the account's CLI, with those of the folder. `more`: the CLI still finds some, so ask again soon. */
  list(account: string, folder?: string): Promise<{
    readonly commands: ReadonlyArray<{ readonly name: string; readonly description: string; readonly hint: string }>;
    readonly more: boolean;
  }>;
}

export interface ModelsApi {
  list(account: string): Promise<readonly ModelInfo[]>;
  /** Every CLI account that T3 knows, with its models. */
  listClis(): Promise<readonly CliInfo[]>;
  /** What the user keeps for every chat: the favourites, and the model of a new chat (`null`: none). */
  preferences(): Promise<{
    readonly favorites: ReadonlyArray<{ readonly account: string; readonly model: string }>;
    readonly defaultModel: ModelChoice | null;
  }>;
  setFavorite(account: string, model: string, favorite: boolean): Promise<void>;
  /** Without a model, there is no default. */
  setDefault(model?: ModelChoice | null): Promise<void>;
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
  readonly signIn: "signed_in" | "signed_out" | "unknown";
  readonly email: string | null;
  readonly status: string;
  readonly message: string | null;
  readonly permissionModes: readonly PermissionMode[];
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
    readonly environment?: ReadonlyArray<{ readonly name: string; readonly value: string; readonly secret: boolean }>;
    readonly config?: Readonly<Record<string, unknown>>;
  }): Promise<void>;
  remove(account: string): Promise<void>;
  /** The user's answer to a CLI whose usage needs a permission (`UsageAccount.access`). */
  setUsageAccess(account: string, access: "allowed" | "denied"): Promise<void>;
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

export interface UsageApi {
  limits(): Promise<readonly UsageLimit[]>;
  accounts(): Promise<readonly UsageAccount[]>;
  /** Spends one reset of the account and cannot be undone. Call it only from the user's own click. */
  redeemReset(
    account: string,
    creditId?: string | null,
  ): Promise<{ readonly outcome: "reset" | "nothingToReset" | "noCredit" | "alreadyRedeemed"; readonly warning: string | null }>;
  context(chatId: string): Promise<{ readonly usedTokens: number | null; readonly contextWindow: number | null }>;
}

export interface TerminalSession {
  write(data: string): Promise<void>;
  resize(columns: number, rows: number): Promise<void>;
  /** Stops watching. The shell keeps running. */
  detach(): void;
  close(): Promise<void>;
}

export interface TerminalApi {
  open(
    input: { readonly chatId: string; readonly terminalId: string; readonly columns: number; readonly rows: number },
    onOutput: (
      output:
        | { readonly type: "data"; readonly data: string }
        /** Whether a program runs in the shell, and its name. T3 looks once a second. */
        | { readonly type: "activity"; readonly running: boolean; readonly command?: string }
        | { readonly type: "exit"; readonly code: number | null },
    ) => void,
  ): Promise<TerminalSession>;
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

/** What the organization of this computer locked. A locked path covers its children, and a parent of a locked path is locked too. */
export interface ManagedPolicySummary {
  readonly organization: string;
  readonly supportUrl?: string;
  readonly lockedSettings: readonly string[];
  /** What the organization chose, for the locked settings that hold one plain value. */
  readonly values: Readonly<Record<string, string | number | boolean | null>>;
}

export interface ManagedPolicyApi {
  /** Null on a computer without a policy. */
  get(): Promise<ManagedPolicySummary | null>;
}

export interface StorageApi {
  /** The size of the engine's own database file and the free space inside it; null when the engine does not say it in time. */
  database(): Promise<{ readonly bytes: number; readonly freeBytes: number } | null>;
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
      /** This account could not list its sessions, so the entry cannot be imported. */
      readonly error?: string;
    }>
  >;
  /** Takes ids of the last `scan`. A folder gives one result for each new chat, all with the same `sessionId`. */
  import(sessionIds: readonly string[]): Promise<ReadonlyArray<{ readonly sessionId: string; readonly chatId: string | null; readonly error: string | null }>>;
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
  pull(chatId: string): Promise<boolean>;
  init(chatId: string): Promise<void>;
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
  /** Gets the branch of a pull request. Start the chat there with `Workspace`. */
  prepare(input: { readonly folder: string; readonly reference: string; readonly workspace: "folder" | "new-worktree" }): Promise<{ readonly branch: string; readonly worktreePath: string | null }>;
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
}

export type PullVerdict = "comment" | "approve" | "request-changes";
export type PullMergeMethod = "merge" | "squash" | "rebase" | "fast-forward";
export type PullHostAction = "ready" | "draft" | "close" | "reopen" | "delete-branch" | "update-branch" | "enable-auto-merge" | "disable-auto-merge" | "revert" | "approve-workflows";

export interface PullRemark {
  readonly id: string;
  readonly author: string;
  readonly body: string;
  readonly createdAt: string;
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
  /** The commit that this answer shows. Give it back with a merge. */
  readonly head: string | null;
  readonly checks: ReadonlyArray<{ readonly name: string; readonly status: "pending" | "action-required" | "success" | "failure" | "skipped" | "neutral" | "cancelled"; readonly description: string | null; readonly url: string | null }>;
  /** Oldest first. */
  readonly events: readonly PullTimelineItem[];
  readonly behindBy: number;
  readonly autoMerge: boolean;
  /** What the host, the rights of the account and the state of the pull request allow now. */
  readonly mergeMethods: readonly PullMergeMethod[];
  readonly actions: readonly PullHostAction[];
  readonly verdicts: readonly PullVerdict[];
  readonly canMerge: boolean;
  readonly patch: string;
  /** The host did not send all lines of the patch. */
  readonly patchCut: boolean;
  /** Changed files that the patch leaves out. */
  readonly omitted: ReadonlyArray<{ readonly path: string; readonly additions: number; readonly deletions: number }>;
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

export interface PullReviewsApi {
  /** `failures`: projects that T3 could not read. The other pulls are complete. */
  list(): Promise<{ readonly pulls: readonly HostedPull[]; readonly failures: ReadonlyArray<{ readonly where: string; readonly reason: string }> }>;
  /** Finds the project that reads the pull request at this address. With a chat, it is the project of the chat. */
  locate(url: string, chatId?: string): Promise<PullAddress>;
  /** `fresh` asks the host again. Without it, T3 can answer from its memory. */
  get(pull: PullAddress, fresh?: boolean): Promise<PullReview>;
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
  readonly entries: ReadonlyArray<{ readonly path: string; readonly kind: "file" | "directory" }>;
  readonly truncated: boolean;
}

/** Paths are relative to the chat's folder. */
export interface FilesApi {
  /** One level with `directory`, all files without it. */
  list(chatId: string, directory?: string): Promise<FileEntries>;
  find(chatId: string, query: string): Promise<FileEntries>;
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

/** What the T3 server and its processes do now. */
export interface DiagnosticsReport {
  readonly checkedAt: string;
  readonly service: { readonly version: string; readonly system: string; readonly pid: number; readonly startedAt: string };
  /** The server first, then its children. `cpu` is percent of one core. `command` is the program without its arguments. */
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
}

export interface DiagnosticsError {
  readonly id: string;
  /** The step of the server that failed. Null when its name could hold user text. */
  readonly code: string | null;
  readonly message: string;
  readonly count: number;
  readonly lastAt: string;
}

export interface DiagnosticsApi {
  /** `fresh` reads the error list again now. Without it the list can be 30 seconds old. */
  read(fresh?: boolean): Promise<DiagnosticsReport>;
  /** Only a child of the server. `startedAt` comes from `read`, so a reused process id is refused. */
  stopProcess(pid: number, startedAt: string): Promise<void>;
  openLogs(): Promise<void>;
}

/** One year of the chats that the engine ran. A part is missing when there is too little for it. No chat names or ids. */
export interface WrappedReport {
  readonly year: number;
  readonly prompts: number;
  readonly chatsDone: number;
  readonly daily: ReadonlyArray<{ readonly day: string; readonly prompts: number }>;
  readonly mainModels?: ReadonlyArray<{ readonly model: string; readonly days: number }>;
  readonly spend?: {
    readonly since: string;
    readonly totalUsd: number;
    readonly models: ReadonlyArray<{ readonly model: string; readonly usd: number }>;
    readonly restUsd: number;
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
  readonly id: string;
  readonly name: string;
  readonly version: string;
  readonly platform: LocalDevicePlatform;
  /** A real phone. Only its owner can turn it on or off. */
  readonly physical: boolean;
  readonly state: "off" | "starting" | "on";
}

export interface DevicesState {
  /** False until `setUp`. T3 looks for no device before that. */
  readonly enabled: boolean;
  readonly status: "off" | "preparing" | "ready" | "failed";
  readonly devices: readonly LocalDevice[];
  /** What a platform misses on this computer. A platform that T3 did not check yet is not here. */
  readonly platforms: ReadonlyArray<{ readonly platform: LocalDevicePlatform; readonly gap: "xcode" | "ios_runtime" | "android_sdk" | "android_device" | null }>;
  readonly agentsAllowed: boolean;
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

export type DeviceInput =
  | { readonly type: "touch"; readonly from: DevicePoint; readonly to: DevicePoint }
  /** `KeyboardEvent.key`. */
  | { readonly type: "key"; readonly key: string }
  | { readonly type: "button"; readonly button: DeviceButtonName }
  | { readonly type: "rotate" }
  /** Asks for a new key frame, when the reader dropped frames. */
  | { readonly type: "refresh" };

/** The H.264 video of a screen. All `data` is base64. */
export type DeviceScreenEvent =
  | { readonly type: "config"; readonly codec: string; readonly description?: string }
  | { readonly type: "frame"; readonly key: boolean; readonly timestamp: number; readonly data: string }
  /** A JPEG to show until the first frame. */
  | { readonly type: "image"; readonly data: string }
  /** iOS only. The video does not turn with the phone, so the reader turns it. */
  | { readonly type: "screen"; readonly width: number; readonly height: number; readonly orientation: DeviceOrientation }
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
  readonly links: readonly PairingLinkInfo[];
  readonly devices: readonly PairedDevice[];
}

/** T3's own phone app on this computer's chats. */
export interface PhoneAccessApi {
  watch(onChange: (state: PhoneAccessState) => void, onError: (error: LocalChatError) => void): () => void;
  /** Starts T3 again and resolves when it runs. `refused` with reason `port_in_use` or `not_started`: nothing changed. */
  setNetworkAccess(enabled: boolean): Promise<void>;
  /** The same restart. `port` is the HTTPS port of Tailscale; without it, the last one. */
  setTailscale(choice: { readonly enabled: boolean; readonly port?: number }): Promise<void>;
  /** Secret: `url` and `appUrl` hold the one-time code, and no other call gives it again. */
  createLink(input: { readonly address: string; readonly label?: string }): Promise<{ readonly id: string; readonly url: string; readonly appUrl: string; readonly expiresAt: string }>;
  cancelLink(linkId: string): Promise<void>;
  revokeDevice(deviceId: string): Promise<void>;
  /** Also cancels the open links. */
  revokeAllDevices(): Promise<void>;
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
  }>;
  /** The run whose agent works in this chat, or the newest run about this chat. */
  runOfChat(chatId: string): Promise<string | null>;
  answer(runId: string, name: string, choice: string, reason?: string): Promise<void>;
  /** Runs the failed step of a paused run again. */
  resume(runId: string): Promise<void>;
  cancel(runId: string): Promise<void>;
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

export interface HandoffApi {
  /** True when the engine is linked to at least one other computer. */
  linked(): Promise<boolean>;
  options(chatId: string): Promise<HandoffOptions>;
  /** Resolves when the move starts or waits. `watch` tells how it ends. A move that waits is forgotten when the engine stops. */
  start(chatId: string, environmentId: string, projectId?: string): Promise<void>;
  /** The same move again, after it failed. */
  retry(chatId: string): Promise<void>;
  /** Keeps a chat here that waits for its move, or takes the message of a failed move away. */
  cancel(chatId: string): Promise<void>;
  /** Null: the chat has no move. */
  watch(chatId: string, onChange: (state: HandoffState | null) => void, onError: (error: LocalChatError) => void): Unsubscribe;
}

/** The one switch for the widgets: their settings section, its search row and the agent tools. Off until a phone app shows widgets. */
export const HOME_WIDGETS_ON = false;

export type HomeWidgetTone = "primary" | "secondary" | "accent" | "success" | "warning" | "danger";

type HomeWidgetLine =
  | { readonly type: "text"; readonly text: string; readonly style?: "title" | "body" | "caption" | "metric"; readonly tone?: HomeWidgetTone }
  | { readonly type: "gauge"; readonly label: string; readonly value: number; readonly valueText?: string; readonly tone?: HomeWidgetTone }
  | { readonly type: "button"; readonly label: string; readonly tone?: HomeWidgetTone };

export type HomeWidgetElement =
  | HomeWidgetLine
  | { readonly type: "list"; readonly items: ReadonlyArray<{ readonly text: string; readonly detail?: string; readonly done?: boolean }> }
  | { readonly type: "row"; readonly items: readonly HomeWidgetLine[] }
  | { readonly type: "counter"; readonly label: string; readonly value: number; readonly tone?: HomeWidgetTone };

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
  dismiss(requestId: string): Promise<void>;
  remove(widgetId: string): Promise<void>;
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
  readonly keepAwake: KeepAwakeApi;
  readonly organise: OrganiseApi;
  readonly slashCommands: SlashCommandsApi;
  readonly models: ModelsApi;
  readonly providers: ProvidersApi;
  readonly usage: UsageApi;
  readonly suggestions: SuggestionsApi;
  readonly terminal: TerminalApi;
  readonly mcp: McpApi;
  readonly mcpScope: McpScopeApi;
  readonly import: ImportApi;
  readonly handoff: HandoffApi;
  readonly homeWidgets: HomeWidgetsApi;
  readonly storage: StorageApi;
  readonly managedPolicy: ManagedPolicyApi;
  readonly changes: ChangesApi;
  readonly git: GitApi;
  readonly pullRequests: PullRequestsApi;
  readonly pullReviews: PullReviewsApi;
  readonly reviewGuides: ReviewGuidesApi;
  readonly issues: IssuesApi;
  readonly issueTrackers: IssueTrackersApi;
  readonly files: FilesApi;
  readonly media: MediaApi;
  readonly devices: DevicesApi;
  readonly phoneAccess: PhoneAccessApi;
  readonly diagnostics: DiagnosticsApi;
  readonly wrapped: WrappedApi;
  readonly workflows: WorkflowsApi;
  readonly connectionState: ConnectionState;
  onConnectionState(listener: (state: ConnectionState) => void): Unsubscribe;
  close(): Promise<void>;
}
