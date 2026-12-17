import type { ExperienceLevel } from "@/features/experience";
import type {
  ServerSetupDraft,
  ServerSetupDraftSlot,
  SetupDraftLock,
  SetupDraftSaveMark,
} from "@/shared/lib/api";
import type { OptimizerCatalogResponse, OptimizerChoice } from "@/shared/types/unified-run";

import { limitCleared } from "./budget-limit";
import { WIZARD_SESSION_KEY, decodeWizardSession, encodeWizardSession } from "./session-state";
import { computeStepIssue } from "./step-issue";
import {
  WIZARD_V2_STEPS,
  presetEngine,
  withLevel,
  wizardSteps,
  type WizardV2State,
} from "./wizard-v2";

/** The server's draft calls of one chat; the app passes the API client, tests pass fakes. */
export interface ChatDraftServer {
  get: (conversationId: string, signal?: AbortSignal) => Promise<ServerSetupDraftSlot>;
  put: (
    conversationId: string,
    draft: ServerSetupDraft,
    baseRevision: number,
    mark: SetupDraftSaveMark,
    keepalive?: boolean,
    signal?: AbortSignal,
  ) => Promise<ServerSetupDraftSlot>;
  delete: (
    conversationId: string,
    revision: number,
    writer: string,
    signal?: AbortSignal,
  ) => Promise<ServerSetupDraftSlot>;
  lock: (
    conversationId: string,
    writer: string,
    takeOver?: boolean,
    signal?: AbortSignal,
  ) => Promise<SetupDraftLock>;
}

/** A change waits this long for the next one before it saves. */
export const SETUP_DRAFT_SAVE_DELAY_MS = 1500;
/**
 * How long a draft call (read, save, delete, lease) may take before it fails.
 * A hung call would otherwise hold the queue, so no later save, launch check
 * or delete could run.
 */
export const SETUP_DRAFT_WRITE_TIMEOUT_MS = 10_000;
// Browsers refuse a keepalive request body over 64 KiB; this leaves room for headers.
const KEEPALIVE_MAX_BYTES = 48 * 1024;
/** The page renews its edit lease this often while it is visible; the server lease lasts 30 s. */
export const SETUP_LOCK_RENEW_MS = 10_000;

/**
 * Who may edit the chat's setup now: this page (`edit`), an agent turn
 * (`agent`), or another browser tab (`other`).
 */
export type LockView = "edit" | "agent" | "other";

/** What a save did. `closed`: the run started, so the chat keeps no draft. */
export type SaveResult = "saved" | "conflict" | "locked" | "failed" | "closed";

/** The first lock and load wait this long after a failure, doubled each time up to the cap. */
export const SETUP_OPEN_RETRY_MS = 1000;
export const SETUP_OPEN_RETRY_MAX_MS = 30_000;
/** A delete that meets an agent turn's lease tries again this often, this many times. */
export const SETUP_REMOVE_RETRY_MS = 5000;
export const SETUP_REMOVE_TRIES = 60;
/**
 * A save that failed (a network drop) tries again after this wait, doubled
 * each time, this many times.
 */
export const SETUP_SAVE_RETRY_MS = 1000;
export const SETUP_SAVE_TRIES = 5;

/**
 * The wait before the next try after failures, doubled each time up to the cap.
 *
 * Args:
 *   failures: The failures so far, at least 1.
 *   firstMs: The wait after the first failure.
 *
 * Returns:
 *   The wait in ms.
 */
export function retryDelay(failures: number, firstMs: number): number {
  return Math.min(firstMs * 2 ** Math.max(0, failures - 1), SETUP_OPEN_RETRY_MAX_MS);
}

/**
 * Wait, or stop early when the signal aborts.
 *
 * Args:
 *   ms: The time to wait.
 *   signal: Ends the wait early.
 */
export function pause(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve();
    const timer = setTimeout(done, ms);
    signal?.addEventListener("abort", done, { once: true });
    function done() {
      clearTimeout(timer);
      signal?.removeEventListener("abort", done);
      resolve();
    }
  });
}

/**
 * Whether the page must not change the chat's setup now: the draft is still
 * loading, another client holds the edit lease, or a newer draft waits.
 *
 * Args:
 *   draft: The lease, the conflict flag and whether the draft is still loading.
 *
 * Returns:
 *   True when edits would not save.
 */
export function draftReadOnly(draft: {
  lock: LockView | null;
  conflict: boolean;
  syncing: boolean;
}): boolean {
  return draft.syncing || draft.conflict || (draft.lock !== null && draft.lock !== "edit");
}

/**
 * Whether a request body is small enough to send with keepalive.
 *
 * Args:
 *   body: The JSON body.
 *
 * Returns:
 *   True when its UTF-8 size is within the keepalive limit.
 */
export function fitsKeepalive(body: string): boolean {
  return new TextEncoder().encode(body).length <= KEEPALIVE_MAX_BYTES;
}

/**
 * Run a server call that fails and cancels itself after ``ms``, or when
 * ``outer`` aborts.
 *
 * Args:
 *   start: Starts the call with the signal it must honour.
 *   ms: The time limit.
 *   outer: The caller's own abort signal.
 *
 * Returns:
 *   The call's result.
 */
function withTimeout<T>(
  start: (signal: AbortSignal) => Promise<T>,
  ms: number,
  outer?: AbortSignal,
): Promise<T> {
  const controller = new AbortController();
  const stop = () => controller.abort();
  outer?.addEventListener("abort", stop);
  if (outer?.aborted) stop();
  const call = start(controller.signal);
  return new Promise<T>((resolve, reject) => {
    // The timer rejects even when the call ignores the signal, so no caller waits for ever.
    const timer = setTimeout(() => {
      controller.abort();
      reject(new Error("setup draft call timed out"));
    }, ms);
    const end = () => {
      clearTimeout(timer);
      outer?.removeEventListener("abort", stop);
    };
    call.then(
      (value) => {
        end();
        resolve(value);
      },
      (err: unknown) => {
        end();
        reject(err);
      },
    );
  });
}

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

// A reload reads this tab's writer id back from here. The page removes it once
// read, so a duplicated tab, which copies sessionStorage, makes its own id.
const TAB_WRITER_KEY = "skynet.setup-draft.writer.v1";
const WRITER_PATTERN = /^page-[A-Za-z0-9_-]{1,59}$/;
// The tab writer's last save count. The server answers with the highest count
// a writer ever sent, so the next page in the tab must count on from it.
const TAB_SEQ_KEY = "skynet.setup-draft.seq.v1";
let tabWriter: string | null = null;
let tabStore: Pick<Storage, "getItem" | "setItem"> | null = null;

/**
 * This browser tab's writer id. Every chat view in the tab, and the page
 * after a reload, uses the same id, so the tab keeps its own edit lease. The
 * server has no lease release, and a new id would meet the old id's lease
 * for 30 s.
 *
 * Returns:
 *   The tab's id.
 */
export function tabWriterId(): string {
  if (tabWriter) return tabWriter;
  const tab = window;
  let kept: string | null = null;
  try {
    tabStore = tab.sessionStorage;
    kept = tab.sessionStorage.getItem(TAB_WRITER_KEY);
    tab.sessionStorage.removeItem(TAB_WRITER_KEY);
  } catch {}
  const id = kept && WRITER_PATTERN.test(kept) ? kept : newPageWriter();
  tabWriter = id;
  tab.addEventListener("pagehide", () => {
    try {
      tab.sessionStorage.setItem(TAB_WRITER_KEY, id);
    } catch {}
  });
  // A page back from the back-forward cache lives on, so the id leaves storage again.
  tab.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    try {
      tab.sessionStorage.removeItem(TAB_WRITER_KEY);
    } catch {}
  });
  return id;
}

// The last save count of each writer in this page. Views of one tab share a
// writer id, so their counts must keep rising across views.
const lastSeqs = new Map<string, number>();

/**
 * The next save count of a writer. The tab writer's count also lives in
 * sessionStorage, so a reloaded page, or one back from the back-forward cache
 * after another page in the tab saved, counts on above every earlier save.
 *
 * Args:
 *   writer: The writer id.
 *
 * Returns:
 *   A count above every earlier one of the writer.
 */
function nextSeq(writer: string): number {
  const store = writer === tabWriter ? tabStore : null;
  let last = lastSeqs.get(writer) ?? 0;
  try {
    last = Math.max(last, Number(store?.getItem(TAB_SEQ_KEY)) || 0);
  } catch {}
  const seq = last + 1;
  lastSeqs.set(writer, seq);
  try {
    store?.setItem(TAB_SEQ_KEY, String(seq));
  } catch {}
  return seq;
}

/**
 * Apply the user's Settings to a setup that the agent made. The agent writes
 * no level of its own choice, no scorer-run cap and the Auto engine.
 *
 * Args:
 *   state: The agent's setup.
 *   prefs: The user's level (null while it loads), scorer-run cap and engine,
 *     the optimizer catalog (null while it loads), and the screen's spending
 *     limit and whether it had a value since the page loaded. Guided keeps the
 *     Optimizer step while the agent's setup is blocked there, while no catalog
 *     for its data mode loaded, or while its spending limit is cleared (SKY-450).
 *
 * Returns:
 *   The setup with the Settings applied.
 */
export function withAgentDraftPrefs(
  state: WizardV2State,
  prefs: {
    level: ExperienceLevel | null;
    maxRuns: number | null;
    engine: OptimizerChoice;
    catalog: OptimizerCatalogResponse | null;
    screenLimit: { maxCostCents: number | null; seen: boolean };
  },
): WizardV2State {
  let next = state;
  const { budget, choice } = next.optimizer;
  const engine = presetEngine(choice, prefs.engine);
  const maxRuns = budget.max_scorer_runs ?? prefs.maxRuns;
  if (engine || maxRuns !== budget.max_scorer_runs) {
    next = {
      ...next,
      optimizer: {
        ...next.optimizer,
        choice: engine ?? choice,
        budget: { ...budget, max_scorer_runs: maxRuns },
      },
    };
  }
  if (!prefs.level) return next;
  // Judged on the agent's setup with the engine applied, not on the screen's.
  // Without a catalog for its mode, an engine that is not available looks ready.
  const mode = next.inputs.mode;
  const issue =
    Boolean(mode) &&
    (prefs.catalog?.data_mode !== mode ||
      computeStepIssue(next, "optimizer", prefs.catalog) !== null);
  // As the screen judges it once restoreSavedLimit ran: a draft with no limit
  // keeps the screen's limit, and "No limit" always comes from the draft.
  const o = next.optimizer;
  const cleared = limitCleared(
    { uncapped: o.budgetUncapped, limit: o.maxCostCents ?? prefs.screenLimit.maxCostCents },
    prefs.screenLimit.seen,
    // The user's layout, as withLevel lays it out: a hidden Guided step is not passed.
    wizardSteps({ ...next, level: prefs.level, step: "task" }, issue),
    next.furthestStep,
  );
  return withLevel(next, prefs.level, issue || cleared);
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
export function chatDraftOf(
  account: string,
  state: WizardV2State,
  now = Date.now(),
): ServerSetupDraft {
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

/**
 * What the page shows after the chat's first load, and the state the server
 * holds from it. Automatic changes (default models, a saved limit) are not
 * edits: without an edit the server's draft wins, and no draft means no save.
 * An edit made while the load ran (an agent pulse, a staged table) joins the
 * server's draft field by field. Only a setup made before the chat existed
 * (`clean` is null) saves over the server's draft whole.
 *
 * Args:
 *   server: The chat's draft, or null when it has none.
 *   edited: The user or the agent changed the setup before the load ended.
 *   local: The state on screen.
 *   clean: The state on screen before the first edit, or null when the
 *     setup began before the chat had an id.
 *
 * Returns:
 *   `load`: the state to show, or null to keep the screen. `saved`: the
 *   state the server holds; a later state that differs from it saves.
 */
export function openedDraft(
  server: WizardV2State | null,
  edited: boolean,
  local: WizardV2State,
  clean: WizardV2State | null,
): { load: WizardV2State | null; saved: WizardV2State | null } {
  if (!edited) return { load: server, saved: server ?? local };
  if (!server || !clean) return { load: null, saved: server };
  return { load: keepUnsent(server, clean, local), saved: server };
}

/**
 * Take the edit lease and read the chat's draft. A failure waits and tries
 * again, longer each time, until it works or the signal aborts.
 *
 * Args:
 *   sync: The chat's draft sync.
 *   signal: Stops the tries.
 *   retryMs: The first wait after a failure.
 *
 * Returns:
 *   The lease, the draft and whether the agent made it, or null when the
 *   signal aborted first.
 */
export async function openChatDraft(
  sync: ChatDraftSync,
  signal: AbortSignal,
  retryMs = SETUP_OPEN_RETRY_MS,
): Promise<{ lock: LockView; server: WizardV2State | null; agentMade: boolean } | null> {
  for (let wait = retryMs; !signal.aborted; wait = Math.min(wait * 2, SETUP_OPEN_RETRY_MAX_MS)) {
    try {
      const lock = await sync.renew(false, signal);
      const server = await sync.load(signal);
      return signal.aborted ? null : { lock, server, agentMade: sync.agentMade };
    } catch {
      await pause(wait, signal);
    }
  }
  return null;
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
  /** The run started: saves stop, and the draft goes. */
  closed = false;
  /** The last read draft came from the agent: no page save made its revision. */
  agentMade = false;
  // The highest seq this instance sent. A draft this page wrote after its
  // launch, even one whose answer never came, carries a seq at or below it.
  private topSeq = 0;
  // Saves sent and not answered yet; a save from a closing page builds on them.
  private putsInFlight = 0;
  // Saves whose answer never came (a timeout, a network drop, a closing page's
  // save). The server may still have taken one; a later save that meets it
  // must not see a conflict.
  private lostSeqs = new Set<number>();
  private queue: Promise<unknown> = Promise.resolve();

  private readonly server: ChatDraftServer;
  readonly conversationId: string;
  private readonly account: string;
  readonly writer: string;
  private readonly removeRetryMs: number;
  private readonly timeoutMs: number;

  /**
   * Args:
   *   server: The draft calls.
   *   conversationId: The chat.
   *   account: The signed-in account.
   *   writer: This tab's id; a new random id by default.
   *   removeRetryMs: The wait before a delete that met an agent's lease tries again.
   *   timeoutMs: The time limit of each server call.
   */
  constructor(
    server: ChatDraftServer,
    conversationId: string,
    account: string,
    writer: string = newPageWriter(),
    removeRetryMs: number = SETUP_REMOVE_RETRY_MS,
    timeoutMs: number = SETUP_DRAFT_WRITE_TIMEOUT_MS,
  ) {
    this.server = server;
    this.conversationId = conversationId;
    this.account = account;
    this.writer = writer;
    this.removeRetryMs = removeRetryMs;
    this.timeoutMs = timeoutMs;
  }

  private call<T>(start: (signal: AbortSignal) => Promise<T>, outer?: AbortSignal): Promise<T> {
    return withTimeout(start, this.timeoutMs, outer);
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
    const slot = await this.call((s) => this.server.get(this.conversationId, s), signal);
    const state = chatDraftState(this.account, slot.draft);
    this.revision = slot.revision;
    this.sent = state;
    this.stale = false;
    // The agent's saves record no writer; a page's save always does.
    this.agentMade = slot.draft !== null && !slot.writer;
    this.lostSeqs.clear();
    return state;
  }

  /**
   * Save a state on top of the known revision. Saves run one after another.
   * A save after a conflict waits for `reload`, so it never writes over the
   * other tab's change.
   *
   * Args:
   *   state: The state to save.
   *   keepalive: Send it so that it still lands when the page closes.
   *
   * Returns:
   *   What the save did.
   */
  save(state: WizardV2State, keepalive = false): Promise<SaveResult> {
    // A save timed after the run started must not bring the draft back. A
    // save queued before remove() still runs, and remove() deletes after it.
    if (this.closed) return Promise.resolve("closed");
    const run = this.queue.then(() => this.write(state, keepalive));
    this.queue = run.catch(() => undefined);
    return run;
  }

  private async write(state: WizardV2State, keepalive: boolean): Promise<SaveResult> {
    if (this.stale) return "conflict";
    if (this.lock !== null && this.lock !== "edit") return "locked";
    const seq = nextSeq(this.writer);
    this.topSeq = Math.max(this.topSeq, seq);
    this.putsInFlight += 1;
    try {
      const draft = chatDraftOf(this.account, state);
      // A body too large for keepalive goes as a normal request, which the
      // closing page may not outlive.
      const outlivesPage = keepalive && fitsKeepalive(JSON.stringify(draft));
      const mark = { writer: this.writer, seq };
      const slot = await this.call((s) =>
        this.server.put(this.conversationId, draft, this.revision, mark, outlivesPage, s),
      ).finally(() => {
        this.putsInFlight -= 1;
      });
      if (!slot.changed) {
        if (slot.writer === this.writer && slot.seq != null && this.lostSeqs.has(slot.seq)) {
          // The newer revision is this page's own lost save: build on it and send again.
          this.lostSeqs.clear();
          this.revision = slot.revision;
          return this.write(state, keepalive);
        }
        this.stale = true;
        return "conflict";
      }
      this.revision = slot.revision;
      this.sent = state;
      this.agentMade = false;
      // A later lost save (a closing page's) may still land on top of this one.
      for (const lost of this.lostSeqs) if (lost <= seq) this.lostSeqs.delete(lost);
      return "saved";
    } catch (err) {
      if (errorCode(err) === SETUP_DRAFT_LOCKED_CODE) {
        // Another client holds the lease: read who, so the page shows the right bar.
        await this.renew().catch(() => undefined);
        return "locked";
      }
      this.lostSeqs.add(seq);
      return "failed";
    }
  }

  /**
   * Send a closing page's state at once with keepalive, outside the save
   * queue: a save that waits for its answer must not hold it back. It builds
   * on the revision that the save in flight makes. The page does not wait
   * for the answer, so a later save that meets this one adopts it.
   *
   * Args:
   *   state: The state on screen.
   */
  sendNow(state: WizardV2State): void {
    if (this.closed || this.stale || (this.lock !== null && this.lock !== "edit")) return;
    const draft = chatDraftOf(this.account, state);
    if (!fitsKeepalive(JSON.stringify(draft))) {
      // A normal request may not outlive the page, so it keeps its place in the queue.
      void this.save(state);
      return;
    }
    const seq = nextSeq(this.writer);
    this.topSeq = Math.max(this.topSeq, seq);
    this.lostSeqs.add(seq);
    const base = this.revision + this.putsInFlight;
    void this.server
      .put(this.conversationId, draft, base, { writer: this.writer, seq }, true)
      .catch(() => undefined);
  }

  /**
   * Read the newer draft and join it with the page's unsent fields.
   *
   * Args:
   *   local: The state on screen, or a reader of it. A reader runs when the
   *     read answers: a change made while the read is on the wire (the
   *     agent's Continue after its write) stays.
   *   shown: The state the page showed as the chat's setup, used when the
   *     page neither saved nor loaded a draft yet (the chat had none).
   *
   * Returns:
   *   The state to show, or null when the chat has no draft now.
   */
  reload(
    local: WizardV2State | (() => WizardV2State),
    shown: WizardV2State | null = null,
  ): Promise<WizardV2State | null> {
    // The read runs in the save queue: a save in flight lands first, so its
    // fields count as sent, and no save overlaps the read.
    const run = this.queue.then(async () => {
      const unsentFrom = this.sent ?? shown;
      const server = await this.load();
      if (!server) return null;
      return keepUnsent(server, unsentFrom, typeof local === "function" ? local() : local);
    });
    this.queue = run.catch(() => undefined);
    return run;
  }

  /**
   * Delete the chat's draft after the run started. The delete waits for the
   * saves before it, and no save runs after it. An agent turn holds the
   * edit lease until the turn ends, so a delete that meets it tries again.
   * It deletes only the launched revision: the one this page launched from,
   * else the one its first read finds, as the agent launched it. This page's
   * own later saves also go. A later write by another client is a new setup
   * and stays. It takes over another tab's lease first; an agent turn's
   * lease stays.
   *
   * Args:
   *   signal: Stops the delete and its tries.
   *   launched: The revision this page launched from, or null when the agent
   *     launched.
   *
   * Returns:
   *   True when the server deleted the draft.
   */
  remove(signal?: AbortSignal, launched: number | null = null): Promise<boolean> {
    this.closed = true;
    const run = this.queue.then(() => this.deleteDraft(signal, launched));
    this.queue = run.catch(() => undefined);
    return run;
  }

  private async deleteDraft(
    signal: AbortSignal | undefined,
    launchedFrom: number | null,
  ): Promise<boolean> {
    await this.renew(true, signal).catch(() => undefined);
    let launched = launchedFrom;
    let readAgain = true;
    for (let tries = 1; !signal?.aborted; tries++) {
      try {
        const read = await this.call((s) => this.server.get(this.conversationId, s), signal);
        launched ??= read.revision;
        if (read.revision !== launched && !this.ownSaveAfter(read, launched)) return false;
        this.revision = read.revision;
        const slot = await this.call(
          (s) => this.server.delete(this.conversationId, this.revision, this.writer, s),
          signal,
        );
        this.revision = slot.revision;
        // A save landed between the read and the delete: read once more. After
        // the agent's launch, that save is still its launch. After this page's
        // launch, only this page's own late save goes with it.
        if (!slot.changed && readAgain) {
          readAgain = false;
          launched = launchedFrom;
          continue;
        }
        if (slot.changed) this.sent = null;
        return slot.changed;
      } catch (err) {
        if (errorCode(err) !== SETUP_DRAFT_LOCKED_CODE || tries >= SETUP_REMOVE_TRIES) return false;
        await pause(this.removeRetryMs, signal);
      }
    }
    return false;
  }

  /**
   * Tell whether a draft is this page's own save after the launched revision.
   *
   * Args:
   *   slot: The draft read from the server.
   *   launched: The launched revision.
   *
   * Returns:
   *   True when this instance wrote the draft after the launch.
   */
  private ownSaveAfter(slot: ServerSetupDraftSlot, launched: number): boolean {
    return (
      slot.revision > launched &&
      slot.writer === this.writer &&
      slot.seq != null &&
      slot.seq <= this.topSeq
    );
  }

  /**
   * Take or renew the edit lease.
   *
   * Args:
   *   takeOver: Move another tab's lease to this page.
   *   signal: Aborts the call.
   *
   * Returns:
   *   Who may edit now.
   */
  async renew(takeOver = false, signal?: AbortSignal): Promise<LockView> {
    this.lock = lockView(
      await this.call(
        (s) => this.server.lock(this.conversationId, this.writer, takeOver, s),
        signal,
      ),
    );
    return this.lock;
  }
}
