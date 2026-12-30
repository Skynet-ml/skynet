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
  readonly needsAnswer: boolean;
  readonly lastError: string | null;
  readonly parentId: string | null;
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
  }): Promise<ChatSummary>;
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
        /** Whether a program runs in the shell. T3 looks once a second. */
        | { readonly type: "activity"; readonly running: boolean }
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
  watchStatus(chatId: string, onChange: (status: GitStatus) => void, onError: (error: LocalChatError) => void): Unsubscribe;
  /**
   * Runs one time, never again after a lost connection. Without `message`, T3 lets a CLI write it.
   * `newBranch` makes a branch first. With `expectedBranch`, T3 refuses when the folder moved to another branch.
   */
  run(
    input: { readonly chatId: string; readonly action: GitAction; readonly message?: string; readonly newBranch?: boolean; readonly expectedBranch?: string; readonly files?: readonly string[] },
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

export interface LocalChat {
  readonly threads: ThreadsApi;
  readonly stream: StreamApi;
  readonly turns: TurnsApi;
  readonly approvals: ApprovalsApi;
  readonly checkpoints: CheckpointsApi;
  readonly worktrees: WorktreesApi;
  readonly chatSettings: ChatSettingsApi;
  readonly slashCommands: SlashCommandsApi;
  readonly models: ModelsApi;
  readonly providers: ProvidersApi;
  readonly usage: UsageApi;
  readonly suggestions: SuggestionsApi;
  readonly terminal: TerminalApi;
  readonly mcp: McpApi;
  readonly import: ImportApi;
  readonly storage: StorageApi;
  readonly changes: ChangesApi;
  readonly git: GitApi;
  readonly pullRequests: PullRequestsApi;
  readonly files: FilesApi;
  readonly media: MediaApi;
  readonly connectionState: ConnectionState;
  onConnectionState(listener: (state: ConnectionState) => void): Unsubscribe;
  close(): Promise<void>;
}
