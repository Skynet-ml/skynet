import type {
  ServerSetupDraft,
  ServerSetupDraftSlot,
  SetupDraftLock,
  SetupDraftSaveMark,
} from "@/shared/lib/api";

import { WIZARD_SESSION_KEY, decodeWizardSession, encodeWizardSession } from "./session-state";
import { WIZARD_V2_STEPS, type WizardV2State } from "./wizard-v2";

/** The server's draft calls of one chat; the app passes the API client, tests pass fakes. */
export interface ChatDraftServer {
  get: (conversationId: string, signal?: AbortSignal) => Promise<ServerSetupDraftSlot>;
  put: (
    conversationId: string,
    draft: ServerSetupDraft,
    baseRevision: number,
    mark: SetupDraftSaveMark,
  ) => Promise<ServerSetupDraftSlot>;
  delete: (conversationId: string, revision: number, writer: string) => Promise<ServerSetupDraftSlot>;
  lock: (conversationId: string, writer: string, takeOver?: boolean) => Promise<SetupDraftLock>;
}

/** A change waits this long for the next one before it saves. */
export const SETUP_DRAFT_SAVE_DELAY_MS = 1500;
/** The page renews its edit lease this often while it is visible; the server lease lasts 30 s. */
export const SETUP_LOCK_RENEW_MS = 10_000;

/**
 * Who may edit the chat's setup now: this page (`edit`), an agent turn
 * (`agent`), or another browser tab (`other`).
 */
export type LockView = "edit" | "agent" | "other";

/** What a save did. */
export type SaveResult = "saved" | "conflict" | "locked" | "failed";

/** The error code of a write from a page that does not hold the edit lease. */
export const SETUP_DRAFT_LOCKED_CODE = "wizard.setup_draft.locked";

/**
 * A random id for this page. It names the page's saves and its edit lease, so
 * two tabs on one chat have two ids.
 *
 * Returns:
 *   An id that the server's writer pattern takes.
 */
export function newPageWriter(): string {
  const random = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
  return `page-${random.replace(/[^A-Za-z0-9_-]/g, "")}`.slice(0, 64);
}

/**
 * The chat's draft body for a wizard state. Secret values stay out, as in
 * `encodeWizardSession`.
 *
 * Args:
 *   account: The signed-in account.
 *   state: The wizard's state.
 *   now: The current time, in epoch ms.
 *
 * Returns:
 *   The body for the server.
 */
export function chatDraftOf(account: string, state: WizardV2State, now = Date.now()): ServerSetupDraft {
  const { cases, stagedDatasetId } = state.inputs;
  return {
    left_at: Math.max(0, Math.floor(now)),
    values: { [WIZARD_SESSION_KEY]: encodeWizardSession(account, state) },
    chat: null,
    // The same rule as the run payload: rows typed into the setup replace the upload.
    staged_dataset_id: cases.length === 0 && stagedDatasetId ? stagedDatasetId : null,
  };
}

/**
 * The wizard state that a chat's draft holds.
 *
 * Args:
 *   account: The signed-in account.
 *   draft: The server's draft, or null.
 *
 * Returns:
 *   The state, or null when the chat has no draft or the draft does not decode.
 */
export function chatDraftState(
  account: string,
  draft: ServerSetupDraft | null,
): WizardV2State | null {
  return decodeWizardSession(
    draft?.values[WIZARD_SESSION_KEY] ?? null,
    account,
    WIZARD_V2_STEPS as readonly string[],
  );
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/**
 * Join a reloaded draft with the user's edits that no save sent yet. A field
 * the user changed since the last save keeps the user's value; every other
 * field takes the server's value.
 *
 * Args:
 *   server: The draft as the server holds it now.
 *   sent: The state of the last save or load, or null when none.
 *   local: The state on screen.
 *
 * Returns:
 *   The state to show.
 */
export function keepUnsent(
  server: WizardV2State,
  sent: WizardV2State | null,
  local: WizardV2State,
): WizardV2State {
  const merged: Record<string, unknown> = { ...server };
  const before = (sent ?? {}) as Record<string, unknown>;
  for (const [key, value] of Object.entries(local)) {
    const old = before[key];
    const theirs = (server as unknown as Record<string, unknown>)[key];
    if (isPlainObject(value) && isPlainObject(theirs)) {
      const slice: Record<string, unknown> = { ...theirs };
      for (const [field, fieldValue] of Object.entries(value)) {
        const oldField = isPlainObject(old) ? old[field] : undefined;
        if (!sent || !Object.is(fieldValue, oldField)) slice[field] = fieldValue;
      }
      merged[key] = slice;
    } else if (!sent || !Object.is(value, old)) merged[key] = value;
  }
  return merged as unknown as WizardV2State;
}

/**
 * Map a lock call's answer to what the page shows.
 *
 * Args:
 *   lock: The server's lease.
 *
 * Returns:
 *   Who may edit.
 */
export function lockView(lock: SetupDraftLock): LockView {
  if (lock.held) return "edit";
  return lock.agent ? "agent" : "other";
}

function errorCode(err: unknown): string | null {
  const code = (err as { code?: unknown } | null)?.code;
  return typeof code === "string" ? code : null;
}

/**
 * The server copy of one chat's setup draft, as one page sees it. The page
 * reads the draft, saves on top of the revision it knows, holds the edit
 * lease, and joins a newer draft with its unsent fields.
 */
export class ChatDraftSync {
  /** The slot revision this page last read or wrote. */
  revision = 0;
  /** The state of this page's last save or load. */
  sent: WizardV2State | null = null;
  /** The server holds a newer draft than the page's last save built on. */
  stale = false;
  lock: LockView | null = null;
  private seq = 0;
  private queue: Promise<unknown> = Promise.resolve();

  private readonly server: ChatDraftServer;
  readonly conversationId: string;
  private readonly account: string;
  readonly writer: string;

  /**
   * Args:
   *   server: The draft calls.
   *   conversationId: The chat.
   *   account: The signed-in account.
   *   writer: This page's id; a new random id by default.
   */
  constructor(
    server: ChatDraftServer,
    conversationId: string,
    account: string,
    writer: string = newPageWriter(),
  ) {
    this.server = server;
    this.conversationId = conversationId;
    this.account = account;
    this.writer = writer;
  }

  /**
   * Read the chat's draft.
   *
   * Args:
   *   signal: Aborts the read.
   *
   * Returns:
   *   The draft's state, or null when the chat has none.
   */
  async load(signal?: AbortSignal): Promise<WizardV2State | null> {
    const slot = await this.server.get(this.conversationId, signal);
    const state = chatDraftState(this.account, slot.draft);
    this.revision = slot.revision;
    this.sent = state;
    this.stale = false;
    return state;
  }

  /**
   * Save a state on top of the known revision. Saves run one after another.
   * A save after a conflict waits for `reload`, so it never writes over the
   * other tab's change.
   *
   * Args:
   *   state: The state to save.
   *
   * Returns:
   *   What the save did.
   */
  save(state: WizardV2State): Promise<SaveResult> {
    const run = this.queue.then(() => this.write(state));
    this.queue = run.catch(() => undefined);
    return run;
  }

  private async write(state: WizardV2State): Promise<SaveResult> {
    if (this.stale) return "conflict";
    if (this.lock !== null && this.lock !== "edit") return "locked";
    this.seq += 1;
    try {
      const slot = await this.server.put(
        this.conversationId,
        chatDraftOf(this.account, state),
        this.revision,
        { writer: this.writer, seq: this.seq },
      );
      if (!slot.changed) {
        this.stale = true;
        return "conflict";
      }
      this.revision = slot.revision;
      this.sent = state;
      return "saved";
    } catch (err) {
      if (errorCode(err) === SETUP_DRAFT_LOCKED_CODE) {
        // Another client holds the lease: read who, so the page shows the right bar.
        await this.renew().catch(() => undefined);
        return "locked";
      }
      return "failed";
    }
  }

  /**
   * Read the newer draft and join it with the page's unsent fields.
   *
   * Args:
   *   local: The state on screen.
   *
   * Returns:
   *   The state to show, or null when the chat has no draft now.
   */
  async reload(local: WizardV2State): Promise<WizardV2State | null> {
    const unsentFrom = this.sent;
    const server = await this.load();
    return server ? keepUnsent(server, unsentFrom, local) : null;
  }

  /**
   * Delete the chat's draft, for example after the run started.
   *
   * Returns:
   *   True when the server deleted it.
   */
  async remove(): Promise<boolean> {
    try {
      const slot = await this.server.delete(this.conversationId, this.revision, this.writer);
      this.revision = slot.revision;
      this.sent = null;
      return slot.changed;
    } catch {
      return false;
    }
  }

  /**
   * Take or renew the edit lease.
   *
   * Args:
   *   takeOver: Move another tab's lease to this page.
   *
   * Returns:
   *   Who may edit now.
   */
  async renew(takeOver = false): Promise<LockView> {
    this.lock = lockView(await this.server.lock(this.conversationId, this.writer, takeOver));
    return this.lock;
  }
}
