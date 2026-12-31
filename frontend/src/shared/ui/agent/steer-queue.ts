/**
 * Codex-style mid-turn input for the agent chats: what the user sends while a
 * turn is still running is either steered into that turn (the agent reads it
 * at its next step) or queued as a follow-up that runs once the chat is idle.
 *
 * The unit-test runner loads it, so its imports have the .ts extension.
 */

import type { AgentMessage } from "./types";
import {
  asMessage,
  asWritten,
  changed,
  joinWritten,
  NO_PARTS,
  type Message,
  type ModelParts,
  // @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
} from "./model-parts.ts";

/** What a message carries besides its text. The queue only keeps it for `send`. */
export type QueuedTurn = Pick<AgentMessage, "hidden" | "media" | "modelTags" | "compaction" | "editOf"> & {
  wizardState?: object;
};

/** The chat's mode when the user wrote a message; undefined where the chat has no modes. */
type TurnMode = AgentMessage["interactionMode"];

/** Starts a follow-up's turn; false when it cannot. `withoutPlan` when the user sent it from a tray that says the model has no plan mode. */
type SendTurn = (message: Message, extra?: QueuedTurn, mode?: TurnMode, withoutPlan?: boolean) => boolean | void;

/** A message the user sent while a turn was running. */
export interface PendingMessage {
  id: string;
  text: string;
  /** The places in `text` that the user did not write. */
  modelParts?: ModelParts;
  /** Such a message goes only as its own turn; a turn that takes files also takes one that has only files. */
  extra?: QueuedTurn;
  /** The message runs in this mode, also when the chat's mode changes while it waits. */
  mode?: TurnMode;
  uncertain?: boolean;
  serverId?: string | null;
  pulling?: boolean;
}

/** Where one chat's queued messages live over a reload. */
export interface QueueRecord {
  /** Names the chat; the queue reads each record once. */
  key: string;
  read: () => ReadonlyArray<Omit<PendingMessage, "id">>;
  write: (items: readonly PendingMessage[]) => void;
}

/** Whether text and files are all that a message holds, so a turn that takes files can take it. */
export function isTextWithFiles({ extra }: PendingMessage): boolean {
  return !extra || Object.entries(extra).every(([name, value]) => name === "media" || !value || (Array.isArray(value) && !value.length));
}

/** What the composer can hold of a message: its text, files and model tags. */
export function editableInComposer({ extra }: PendingMessage): boolean {
  return !extra || !(extra.hidden || extra.compaction || extra.editOf || extra.wizardState);
}

export interface SteerQueueSnapshot {
  maxLength?: number;
  paused: boolean;
  /** Steer stopped the turn and its message goes next, so the queue is `paused` only for a moment. */
  interrupting?: boolean;
  /** Follow-ups waiting for the chat to go idle, sent in order. */
  queued: readonly PendingMessage[];
  /** Messages handed to the running turn that the agent has not read yet. */
  steering: readonly PendingMessage[];
  /** A turn is running and accepts steering right now. */
  canSteer: boolean;
  /** The running turn is in plan mode, so it also takes a message that asks for a plan. */
  takesPlans?: boolean;
  /** Files can go while the turn runs: they `join` it, or `wait` for its end. Undefined when a message must be text. */
  files?: "join" | "wait";
}

/** How one steerable turn takes messages in and gives back unread ones. */
export interface SteerChannel {
  /** The turn only plans, so it can take a message that the user wrote in plan mode. */
  plans?: boolean;
  /** Apply delivery proof through the owner's normal transcript path. */
  onApplied?: (event: { ids: string[]; text: string; modelParts?: ModelParts; media?: AgentMessage["media"] }) => void;
  /** Whether the turn takes files now; without it, the chat sends no files while a turn runs. */
  files?: () => boolean;
  /** Posts one message into the turn; resolves its server id, or null when
   *  the turn cannot take it. */
  post: (message: Message, media?: AgentMessage["media"]) => Promise<string | null>;
  /** Takes back explicit ids and reports messages already read by the agent. */
  withdraw: (ids: string[]) => Promise<{ ids: string[]; delivered?: string[] }>;
  /**
   * Puts a follow-up in the queue that all windows of the chat share. False when it must wait here. `open` tells
   * directly before the message goes whether it still may. An error means that nobody knows if it arrived.
   */
  queue?: (item: PendingMessage & { serverId: string }, open: () => boolean) => Promise<boolean>;
  /** Whether the chat still has work or messages in the shared queue. They go before the ones that wait here. */
  waits?: () => Promise<boolean>;
}

interface SteerEntry extends PendingMessage {
  discarded?: boolean;
  turn: number;
  serverId: string | null;
  posting: Promise<void>;
  /** Being deleted or edited; actions wait for its withdrawal. */
  pulling: boolean;
}

const messageOf = ({ text, modelParts }: PendingMessage): Message =>
  asMessage({ text, modelParts: modelParts ?? NO_PARTS });

/** The text fields of an entry that holds `message`. */
const fieldsOf = (message: Message): Pick<PendingMessage, "text" | "modelParts"> =>
  typeof message === "string" ? { text: message } : { text: message.text, modelParts: message.modelParts };

const modeField = (mode: TurnMode): Pick<PendingMessage, "mode"> => (mode ? { mode } : {});

const extraField = (extra?: QueuedTurn): Pick<PendingMessage, "extra"> => (extra ? { extra } : {});

const trimmed = (message: Message) => changed(message, (text) => text.trim());

/** How long the messages here wait before they ask again whether the shared queue is empty. */
const SHARED_WAIT_MS = 2_000;

const EMPTY: SteerQueueSnapshot = { queued: [], steering: [], canSteer: false, paused: false };

/**
 * One chat's queued follow-ups and in-flight steers. The owner reports when
 * the chat is busy (`setBusy`), opens each steerable turn (`openTurn`) and
 * reports applied steers; the queue sends its head through `send` whenever
 * the chat goes idle, one at a time. When a steerable turn ends, steers the
 * agent never read are withdrawn and put at the front of the queue.
 */
export class SteerQueue {
  private queued: PendingMessage[] = [];
  private steering: SteerEntry[] = [];
  private busy = false;
  // Why the queue is held. `release` states when a hold ends.
  private paused: false | "stop" | "failure" = false;
  private settling = 0;
  private turn = 0;
  private channel: SteerChannel | null = null;
  // A steer can be applied before its POST resolves with the id.
  private appliedIds = new Set<string>();
  private snapshot: SteerQueueSnapshot = EMPTY;
  private listeners = new Set<() => void>();
  private nextId = 0;
  private pumpScheduled = false;
  // The queued item to send first once an interrupted turn ends, even if Stop paused the tray.
  private interruptId: string | null = null;
  private interruptWithoutPlan = false;
  // Posts go out one after another so the agent reads steers in list order.
  private postChain: Promise<void> = Promise.resolve();
  // The same for the shared queue.
  private handChain: Promise<void> = Promise.resolve();
  private waits: SteerChannel["waits"];
  private asking = false;
  private withdrawals = new Set<Promise<unknown>>();
  private send: SendTurn;
  private maxLength = 20_000;
  private pullOperations = new Map<string, Promise<boolean>>();
  private settlingOperations = new Map<string, Promise<void>>();
  private trayOrder: string[] = [];
  private record: QueueRecord | null = null;
  // The items of the last write, so a queue that did not change never writes over a newer one.
  private recorded: readonly PendingMessage[] = [];

  private currentMode: () => TurnMode = () => undefined;

  constructor(send: SendTurn = () => {}, maxLength = 20_000) {
    this.send = send;
    this.maxLength = maxLength;
    this.snapshot = { ...EMPTY, maxLength };
  }

  /** Replace what starts a follow-up's turn (the owner's latest `send`), and what reads the chat's mode. */
  setSend(send: SendTurn, currentMode = this.currentMode): void {
    this.send = send;
    this.currentMode = currentMode;
  }

  setMaxLength(maxLength: number): void {
    if (this.maxLength === maxLength) return;
    this.maxLength = maxLength;
    this.emit();
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): SteerQueueSnapshot => this.snapshot;

  /** True while anything is queued or awaiting the agent. */
  hasPending(): boolean {
    return this.queued.length > 0 || this.steering.length > 0;
  }

  /**
   * Report whether a turn is running. Going idle ends the open steerable turn
   * (done, error, or stop) and then sends the queue's head. A turn that
   * `failed` holds pending input instead, so an error never starts more paid
   * turns on its own.
   */
  setBusy(busy: boolean, failed = false): void {
    if (!busy && failed && this.busy && !this.paused && this.holdsInput()) {
      this.paused = "failure";
      this.emit();
    }
    if (!busy && this.channel) {
      this.endTurn();
      return;
    }
    if (!busy && !this.busy) return;
    if (this.busy === busy) return;
    this.busy = busy;
    this.emit();
    if (!busy) this.schedulePump();
  }

  /** A steerable turn started; `channel` delivers messages into it. */
  openTurn(channel: SteerChannel): void {
    if (this.channel) this.endTurn();
    this.turn += 1;
    this.channel = channel;
    this.waits = channel.waits;
    this.busy = true;
    this.appliedIds = new Set();
    this.postChain = Promise.resolve();
    this.emit();
  }

  /**
   * The open steerable turn ended. Steers it never read are withdrawn and put
   * at the front of the queue, so they run as the next turn.
   */
  private endTurn(): void {
    const channel = this.channel;
    const turn = this.turn;
    const entries = this.steering.filter((e) => e.turn === turn);
    this.channel = null;
    this.busy = false;
    if (!channel || entries.length === 0) {
      this.emit();
      this.schedulePump();
      return;
    }
    this.settling += 1;
    this.emit();
    const operation = this.settle(entries, channel, this.postChain);
    for (const entry of entries) this.settlingOperations.set(entry.id, operation);
    const finish = () => {
      for (const entry of entries) this.settlingOperations.delete(entry.id);
      this.schedulePump();
    };
    void operation.then(finish, finish);
  }

  private async withdraw(channel: SteerChannel, entries: SteerEntry[]): Promise<SteerEntry[] | null> {
    const ids = entries.map((e) => e.serverId as string);
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        const result = await channel.withdraw(ids);
        const delivered = entries.filter((entry) => this.steering.includes(entry) &&
          (result.delivered?.includes(entry.serverId as string) ?? !result.ids.includes(entry.serverId as string)));
        if (delivered.length) {
          const ids = delivered.map((entry) => entry.serverId as string);
          const media = delivered.flatMap((entry) => entry.extra?.media ?? []);
          channel.onApplied?.({
            ids,
            ...fieldsOf(asMessage(joinWritten(delivered.map(messageOf), "\n\n"))),
            ...(media.length ? { media } : {}),
          });
          this.applied(ids);
        }
        return entries.filter((entry) => !delivered.includes(entry)).map((entry) => {
          if (!result.ids.includes(entry.serverId as string)) entry.uncertain = true;
          return entry;
        });
      } catch (error) {
        const status = (error as { status?: number }).status;
        const retryable = error instanceof TypeError || (error as { cause?: unknown }).cause instanceof TypeError || (status !== undefined && status >= 500);
        if (!retryable || attempt === 2) return null;
        await new Promise((resolve) => setTimeout(resolve, 50 * 2 ** attempt));
      }
    }
    return null;
  }

  private async settle(entries: SteerEntry[], channel: SteerChannel, postChain: Promise<void>): Promise<void> {
    try {
      await Promise.allSettled([...this.withdrawals, postChain]);
      await Promise.allSettled(entries.map((e) => e.posting));
      const live = entries.filter((e) => e.serverId !== null && this.steering.includes(e));
      let returned: SteerEntry[] = [];
      let unknown = false;
      if (live.length > 0) {
        const outcome = await this.withdraw(channel, live);
        returned = outcome ?? live;
        unknown = outcome === null;
      }
      returned = returned.filter((e) => this.steering.includes(e) && (!e.discarded || unknown || e.uncertain));
      this.steering = this.steering.filter((e) => !entries.includes(e));
      this.returnToQueue(returned.map((entry) => ({ ...this.pendingOf(entry), uncertain: Boolean(unknown || entry.uncertain) })));
    } finally {
      this.settling -= 1;
      this.emit();
      if (this.interruptId) this.schedulePump();
    }
  }

  /** The agent read these steers; their text is already in the stream. */
  applied(ids: readonly string[]): boolean {
    const fresh = ids.some((id) => !this.appliedIds.has(id));
    for (const id of ids) this.appliedIds.add(id);
    const before = this.steering.length + this.queued.length;
    const applied = this.steering.filter((e) => e.serverId !== null && this.appliedIds.has(e.serverId));
    this.steering = this.steering.filter((e) => !applied.includes(e));
    const appliedIds = new Set(ids);
    this.queued = this.queued.filter((item) => !item.serverId || !appliedIds.has(item.serverId));
    if (this.steering.length + this.queued.length !== before) this.emit();
    return fresh;
  }

  /** Deliver `message` into the running turn, or queue it when none can take it. */
  steer(message: Message, mode = this.currentMode(), extra?: QueuedTurn): void {
    const fields = fieldsOf(trimmed(message));
    if (!fields.text && !extra) return;
    const channel = this.channel;
    if (!channel || !this.busy || !this.takes(channel, mode, extra)) {
      this.enqueue(message, extra, false, mode);
      return;
    }
    const entry: SteerEntry = {
      id: this.makeId(),
      ...fields,
      ...extraField(extra),
      ...modeField(mode),
      turn: this.turn,
      serverId: null,
      posting: Promise.resolve(),
      pulling: false,
    };
    const queuedIndex = this.trayOrder.findIndex((id) => this.queued.some((item) => item.id === id));
    this.trayOrder.splice(queuedIndex < 0 ? this.trayOrder.length : queuedIndex, 0, entry.id);
    this.post(entry, channel);
    this.steering = [...this.steering, entry];
    this.emit();
  }

  /** A steer runs in the turn's own mode, so a request for a plan must not join a turn that can change files. */
  private takes(channel: SteerChannel, mode: TurnMode, extra?: QueuedTurn): boolean {
    if (extra && !(channel.files?.() && isTextWithFiles({ id: "", text: "", extra }))) return false;
    return mode !== "plan" || Boolean(channel.plans);
  }

  private post(entry: SteerEntry, channel: SteerChannel, prior?: Promise<void>): void {
    const fallBack = (uncertain = false) => {
      if (!this.steering.includes(entry)) return;
      this.steering = this.steering.filter((e) => e !== entry);
      if (!entry.discarded || uncertain) {
        this.returnToQueue([{ id: entry.id, ...fieldsOf(messageOf(entry)), ...extraField(entry.extra), ...modeField(entry.mode), uncertain }]);
      }
      this.emit();
      this.schedulePump();
    };
    entry.posting = (prior ?? this.postChain).catch(() => {}).then(() => channel.post(messageOf(entry), entry.extra?.media)).then(
        (serverId) => {
          if (!serverId) {
            fallBack();
            return;
          }
          entry.serverId = serverId;
          if (this.appliedIds.has(serverId)) this.applied([serverId]);
        },
        (error: unknown) => {
          const status = (error as { status?: number }).status;
          fallBack(!(status !== undefined && status >= 400 && status < 500));
        },
    );
    if (prior === undefined) this.postChain = entry.posting;
  }

  /**
   * Take one steer back from the running turn before the agent reads it.
   * Resolves true when it came back; false when the agent already read it
   * (it then shows in the transcript) or its turn has ended.
   */
  private async pull(entry: SteerEntry): Promise<boolean> {
    entry.pulling = true;
    this.emit();
    const pending = [...this.withdrawals];
    const operation = Promise.allSettled(pending).then(() => this.pullEntry(entry));
    this.pullOperations.set(entry.id, operation);
    this.withdrawals.add(operation);
    try {
      return await operation;
    } finally {
      entry.pulling = false;
      this.withdrawals.delete(operation);
      this.pullOperations.delete(entry.id);
    }
  }

  private async pullEntry(entry: SteerEntry): Promise<boolean> {
    const channel = this.channel;
    if (!channel || entry.turn !== this.turn) return false;
    entry.pulling = true;
    this.emit();
    await entry.posting;
    let returned = false;
    if (entry.serverId !== null && this.steering.includes(entry)) {
      const back = await this.withdraw(channel, [entry]);
      if (back === null) {
        if (this.steering.includes(entry)) {
          this.returnToQueue([{ ...this.pendingOf(entry), uncertain: true }]);
        }
      } else {
        returned = back.includes(entry) && this.steering.includes(entry) && !entry.uncertain;
        if (entry.uncertain && this.steering.includes(entry)) {
          this.returnToQueue([{ ...this.pendingOf(entry), uncertain: true }]);
        }
      }
      this.steering = this.steering.filter((e) => e !== entry);
    }
    entry.pulling = false;
    if (returned) this.steering = this.steering.filter((e) => e !== entry);
    this.emit();
    return returned;
  }

  /** Delete a pending message: dropped from the queue, or taken back from
   *  the running turn when the agent has not read it yet. */
  remove(id: string): void {
    if (this.take(id) !== null) return;
    const settling = this.settlingOperations.get(id);
    if (settling) {
      void settling.then(() => {
        if (!this.queued.find((item) => item.id === id)?.uncertain) this.take(id);
      });
      return;
    }
    const entry = this.steering.find((e) => e.id === id);
    if (entry) {
      entry.discarded = true;
      void (this.pullOperations.get(entry.id) ?? this.pull(entry));
    }
  }

  /** Pull a pending message out for editing; resolves the message, or null when
   *  the agent already read it. */
  async edit(id: string): Promise<Message | null> {
    const queued = this.take(id);
    if (queued !== null) return queued;
    const settling = this.settlingOperations.get(id);
    if (settling) {
      await settling;
      if (this.queued.find((item) => item.id === id)?.uncertain) return null;
      return this.take(id);
    }
    const entry = this.steering.find((e) => e.id === id);
    if (!entry) return null;
    if (entry.pulling) {
      await this.pullOperations.get(entry.id);
      return this.edit(id);
    }
    return (await this.pull(entry)) ? messageOf(entry) : null;
  }

  /** Put the queued follow-ups in the order of `ids`. */
  reorderQueued(ids: readonly string[]): void {
    const byId = new Map(this.queued.map((q) => [q.id, q]));
    const next = ids.map((id) => byId.get(id)).filter((q): q is PendingMessage => q !== undefined);
    // The tray does not show a hidden message, so its id is not in `ids`.
    const unlisted = this.queued.filter((q) => q.extra?.hidden && !ids.includes(q.id));
    if (next.length + unlisted.length !== this.queued.length) return;
    ids = [...unlisted.map((q) => q.id), ...ids];
    this.queued = [...unlisted, ...next];
    let index = 0;
    this.trayOrder = this.trayOrder.map((id) => byId.has(id) ? ids[index++]! : id);
    this.emit();
  }

  /**
   * Put the steers in the order of `ids`. The turn's unread steers are taken
   * back and posted again in the new order, since the agent reads them in
   * the order they arrived.
   */
  reorderSteering(ids: readonly string[]): void {
    const byId = new Map(this.steering.map((e) => [e.id, e]));
    const next = ids.map((id) => byId.get(id)).filter((e): e is SteerEntry => e !== undefined);
    if (next.length !== this.steering.length) return;
    this.steering = next;
    this.trayOrder = [...ids, ...this.trayOrder.filter((id) => !ids.includes(id))];
    this.emit();
    const channel = this.channel;
    if (!channel) return;
    const turn = this.turn;
    const prior = this.postChain;
    const pending = [...this.withdrawals];
    const repost = async () => {
      await Promise.allSettled(pending);
      await prior;
      if (this.channel !== channel || this.turn !== turn) return;
      const live = this.steering.filter((e) => e.turn === turn && e.serverId !== null && !e.pulling);
      if (live.length === 0) return;
      const returned = await this.withdraw(channel, live);
      const unknown = (returned ?? live).filter((entry) => this.steering.includes(entry) &&
        (returned === null || entry.uncertain));
      this.returnToQueue(unknown.map((entry) => ({ ...this.pendingOf(entry), uncertain: true })));
      const back = (returned ?? []).filter((e) => this.steering.includes(e) && !e.discarded && !e.uncertain);
      this.steering = this.steering.filter((e) => !live.includes(e) || back.includes(e));
      if (returned === null || this.channel !== channel || this.turn !== turn) {
        // Unknown outcomes stay paused; a finished turn returns unread input.
        this.steering = this.steering.filter((e) => !back.includes(e));
        this.returnToQueue(back.map((entry) => ({ ...this.pendingOf(entry), uncertain: returned === null })));
        this.emit();
        this.schedulePump();
        return;
      }
      let chain = Promise.resolve();
      for (const entry of back) {
        entry.serverId = null;
        this.post(entry, channel, chain);
        chain = entry.posting;
      }
      await chain;
    };
    const operation = repost();
    this.withdrawals.add(operation);
    const finish = () => this.withdrawals.delete(operation);
    void operation.then(finish, finish);
    this.postChain = operation;
  }

  /** Hold `message` until the chat is idle, then send it as its own turn; `first` puts it before the rest. */
  enqueue(message: Message, extra?: QueuedTurn, first = false, mode = this.currentMode()): void {
    const item = this.add(message, extra, first, mode);
    if (item && !first) this.handOver(item);
  }

  /** Give a follow-up to the queue that all windows share. It stays in the tray until that queue has it. */
  private handOver(item: PendingMessage): void {
    const channel = this.channel;
    if (!channel?.queue || !this.busy || this.paused || item.text.length > this.maxLength || !isTextWithFiles(item)) return;
    // The shared queue has one mode for all its messages: the mode of the chat.
    if ((item.mode === "plan") !== Boolean(channel.plans)) return;
    // A message that waits here goes first, but one with an unknown outcome waits only for the user.
    const lets = (other: PendingMessage) => Boolean(other.pulling || other.uncertain);
    if (this.queued.some((other) => other !== item && !lets(other))) return;
    const { queue } = channel;
    const moving = { ...item, serverId: crypto.randomUUID(), pulling: true };
    this.queued = this.queued.map((other) => (other === item ? moving : other));
    this.emit();
    const open = () => {
      const at = this.queued.indexOf(moving);
      return at >= 0 && !this.paused && this.queued.slice(0, at).every(lets);
    };
    const settle = (back: PendingMessage[]) => {
      this.queued = this.queued.flatMap((other) => (other === moving ? back : [other]));
      this.emit();
      this.schedulePump();
    };
    this.handChain = this.handChain
      .then(() => open() && queue(moving, open))
      .then(
        (taken) => settle(taken ? [] : [item]),
        () => settle([{ ...item, uncertain: true }]),
      );
  }

  private add(message: Message, extra?: QueuedTurn, first = false, mode = this.currentMode()): PendingMessage | null {
    const fields = fieldsOf(trimmed(message));
    if (!fields.text && !extra) return null;
    // Once the held tray is gone, new input is a new intent.
    if (!this.showsInput()) this.paused = false;
    const item = { id: this.makeId(), ...fields, ...extraField(extra), ...modeField(mode) };
    this.queued = first ? [item, ...this.queued] : [...this.queued, item];
    if (first) this.trayOrder.unshift(item.id);
    else this.trayOrder.push(item.id);
    this.emit();
    this.schedulePump();
    return item;
  }

  /**
   * The user starts a turn; `failureOver` when it sends the failed message again, or when that
   * message already went. This is the one rule for the end of a hold, besides a send from the
   * tray (`promote`, `interrupt`) and `clear`:
   * - A failed turn's hold ends when the user sends its message again, and the rest follows that turn.
   * - The automatic retry does not call this, so the hold stays. After that retry works, the
   *   user's next message ends the hold.
   * - A Stop's hold stays, because the tray shows it and the user can send from there.
   * - A hold with nothing in the tray ends with any turn, because the user cannot see or end it.
   */
  release(failureOver: boolean): void {
    if ((failureOver && this.paused === "failure") || !this.showsInput()) this.paused = false;
    this.emit();
  }

  /** Remove every queued follow-up and return them, to move them to another chat. One on its way to the shared queue stays. */
  drain(): readonly PendingMessage[] {
    const items = this.queued.filter((item) => !item.pulling);
    this.queued = this.queued.filter((item) => item.pulling);
    this.emit();
    return items;
  }

  /** Remove a queued follow-up and return its message (null when gone). */
  take(id: string): Message | null {
    const item = this.queued.find((q) => q.id === id);
    if (!item || item.pulling) return null;
    this.queued = this.queued.filter((q) => q !== item);
    this.emit();
    return messageOf(item);
  }

  /**
   * Steer a queued follow-up: into the running turn at its next step, or, when
   * a paused queue is idle, send it now and let the queue continue after it.
   */
  promote(id: string, withoutPlan = false): void {
    const item = this.queued.find((entry) => entry.id === id);
    if (!item || item.uncertain || item.pulling || item.text.length > this.maxLength) return;
    if (this.channel && this.busy) {
      if (!this.takes(this.channel, item.mode, item.extra)) return;
      const message = this.take(id);
      if (message !== null) this.steer(message, item.mode, item.extra);
      return;
    }
    if (this.busy || !this.paused) return;
    // After Stop the tray shows Steer while unread steers are still being
    // withdrawn; wait for them instead of dropping the click.
    if (this.settling > 0) {
      void Promise.allSettled([...this.settlingOperations.values()]).then(() => this.promote(id, withoutPlan));
      return;
    }
    this.paused = false;
    this.sendItem(item, withoutPlan);
  }

  /**
   * Send a queued follow-up as the next turn, ahead of the rest. The caller
   * stops the running turn; the item goes out as soon as that turn ends.
   */
  interrupt(id: string, withoutPlan = false): void {
    const item = this.queued.find((entry) => entry.id === id);
    if (!item || item.uncertain || item.pulling || item.text.length > this.maxLength) return;
    this.interruptId = id;
    this.interruptWithoutPlan = withoutPlan;
    if (!this.busy) this.schedulePump();
  }

  /** Queue `message` and send it first once the running turn ends; the caller stops that turn. */
  interruptWith(message: Message, extra?: QueuedTurn): void {
    const item = this.add(message, extra);
    if (item) this.interrupt(item.id);
  }

  /** End a hold: send the next follow-up now, or let the queue go on after the running turn. */
  resume(withoutPlan = false): void {
    const next = this.queued.find((item) => !item.uncertain && !item.pulling);
    if (next && !this.busy) {
      this.promote(next.id, withoutPlan);
      return;
    }
    this.paused = false;
    this.emit();
    this.schedulePump();
  }

  /**
   * Keep the queued follow-ups in `record`. The ones already in it come back first and held, because
   * the user, and not a page load, starts a paid turn.
   */
  keepIn(record: QueueRecord): void {
    if (this.record?.key === record.key) return;
    this.record = record;
    this.recorded = [];
    const kept = record.read().map((item) => ({ ...item, id: this.makeId() }));
    if (kept.length) {
      this.queued = [...kept, ...this.queued];
      this.trayOrder.unshift(...kept.map((item) => item.id));
      this.paused = "stop";
    }
    this.emit();
  }

  private writeRecord(): void {
    const items = this.queued.filter((item) => !item.extra?.hidden);
    const same = items.length === this.recorded.length && items.every((item, i) => item === this.recorded[i]);
    if (!this.record || same) return;
    this.recorded = items;
    this.record.write(items);
  }

  /** Pull the last queued follow-up back out for editing. */
  recallLast(): Message | null {
    const last = this.queued[this.queued.length - 1];
    return last && !last.extra ? this.take(last.id) : null;
  }

  /** Drop everything (a new chat or a reset). */
  clear(): void {
    this.queued = [];
    this.steering = [];
    this.paused = false;
    this.interruptId = null;
    this.trayOrder = [];
    this.emit();
  }

  /** Let go of the chat: another window has it now, so its record keeps the queued follow-ups. */
  leave(): void {
    this.record = null;
    this.clear();
  }

  /** Hold pending input after a user Stop, including steers still being withdrawn. */
  pause(): void {
    // An empty tray has nothing to hold; pausing it would hold later Tab input.
    if (this.holdsInput()) this.paused = "stop";
    this.emit();
  }

  private holdsInput(): boolean {
    return this.queued.length > 0 || this.showsInput();
  }

  /** `holdsInput`, without the hidden messages that the tray does not show. */
  private showsInput(): boolean {
    return this.queued.some((item) => !item.extra?.hidden) || this.steering.length > 0 ||
      this.settling > 0 || this.withdrawals.size > 0;
  }

  private makeId(): string {
    this.nextId += 1;
    return `pending-${this.nextId}`;
  }

  private pendingOf(entry: SteerEntry): PendingMessage {
    return { id: entry.id, ...fieldsOf(messageOf(entry)), ...extraField(entry.extra), ...modeField(entry.mode), serverId: entry.serverId };
  }

  private returnToQueue(entries: PendingMessage[]): void {
    const combined = [...entries, ...this.queued];
    const returned = combined.filter((entry) => this.trayOrder.includes(entry.id));
    returned.sort((a, b) => this.trayOrder.indexOf(a.id) - this.trayOrder.indexOf(b.id));
    this.queued = [...returned, ...combined.filter((entry) => !this.trayOrder.includes(entry.id))];
  }

  private emit(): void {
    const liveIds = new Set([...this.queued, ...this.steering].map((entry) => entry.id));
    this.trayOrder = this.trayOrder.filter((id) => liveIds.has(id));
    this.writeRecord();
    this.snapshot = {
      maxLength: this.maxLength,
      queued: this.queued.filter((item) => !item.extra?.hidden),
      steering: this.steering.map((entry) => ({
        id: entry.id,
        ...fieldsOf(messageOf(entry)),
        ...extraField(entry.extra),
        ...modeField(entry.mode),
        pulling: entry.pulling,
      })),
      canSteer: this.busy && this.channel !== null,
      takesPlans: Boolean(this.channel?.plans),
      ...(this.channel?.files ? { files: this.channel.files() ? "join" : "wait" } : {}),
      paused: this.paused !== false,
      interrupting: this.queued.some((item) => item.id === this.interruptId),
    };
    for (const listener of this.listeners) listener();
  }

  // Deferred so the owner's turn-end handler finishes before the next turn
  // starts, and coalesced so two idle signals never send two messages.
  private schedulePump(): void {
    if (this.pumpScheduled) return;
    this.pumpScheduled = true;
    queueMicrotask(() => {
      this.pumpScheduled = false;
      this.pump();
    });
  }

  private pump(asked = false): void {
    if (this.busy || this.settling > 0) return;
    const interrupt = this.queued.find((item) => item.id === this.interruptId);
    this.interruptId = null;
    if (interrupt) {
      this.paused = false;
      this.sendItem(interrupt, this.interruptWithoutPlan);
      return;
    }
    if (this.paused || this.queued.some((item) => item.pulling)) return;
    const head = this.queued.find((item) => !item.uncertain);
    if (!head) return;
    if (this.waits && !asked) {
      void this.askShared(this.waits);
      return;
    }
    // The tray does not show a hidden message, so it goes on and the server refuses it.
    if (head.text.length > this.maxLength && !head.extra?.hidden) {
      this.paused = "stop";
      this.emit();
      return;
    }
    this.sendItem(head);
  }

  /** Sends the head when the shared queue is empty. */
  private async askShared(waits: NonNullable<SteerChannel["waits"]>): Promise<void> {
    if (this.asking) return;
    this.asking = true;
    // An engine that does not answer refuses the message itself, and the chat shows why.
    const more = await waits().catch(() => false);
    if (more) await new Promise((resolve) => setTimeout(resolve, SHARED_WAIT_MS));
    this.asking = false;
    this.pump(!more);
  }

  /** Send one queued item as its own turn; a refused send restores and pauses the tray. */
  private sendItem(item: PendingMessage, withoutPlan = false): void {
    const queued = this.queued;
    const order = this.trayOrder;
    this.queued = this.queued.filter((entry) => entry !== item);
    this.emit();
    if (!this.startSend(item, withoutPlan)) {
      this.queued = queued;
      this.trayOrder = order;
      this.paused = "stop";
      this.emit();
    }
  }

  private startSend(item: PendingMessage, withoutPlan: boolean): boolean {
    this.busy = true;
    if (this.send(messageOf(item), item.extra, item.mode, withoutPlan) !== false) return true;
    this.busy = false;
    return false;
  }
}

/** The mid-turn surface a chat hands to its composer. */
export interface MidTurnQueue extends SteerQueueSnapshot {
  steer: (message: Message, extra?: QueuedTurn) => void;
  queue: (message: Message, extra?: QueuedTurn) => void;
  promote: (id: string, withoutPlan?: boolean) => void;
  interrupt: (id: string, withoutPlan?: boolean) => void;
  interruptWith: (message: Message, extra?: QueuedTurn) => void;
  /** Pulls a queued or unread steered message out; resolves the message, or
   *  null when the agent already read it. */
  edit: (id: string) => Promise<Message | null>;
  /** End a hold of the queue. */
  resume: (withoutPlan?: boolean) => void;
  /** Keep the queue over a reload. */
  keepIn: (record: QueueRecord) => void;
  remove: (id: string) => void;
  reorderQueued: (ids: readonly string[]) => void;
  reorderSteering: (ids: readonly string[]) => void;
  recallLast: () => Message | null;
}

/** Bind a snapshot to the store it came from. The store is looked up lazily so
 *  a caller may resolve it per call (e.g. the displayed session's). */
export function midTurnOf(
  getStore: () => SteerQueue | null,
  snapshot: SteerQueueSnapshot,
): MidTurnQueue {
  return {
    ...snapshot,
    steer: (message, extra) => getStore()?.steer(message, undefined, extra),
    queue: (message, extra) => getStore()?.enqueue(message, extra),
    promote: (id, withoutPlan) => getStore()?.promote(id, withoutPlan),
    interrupt: (id, withoutPlan) => getStore()?.interrupt(id, withoutPlan),
    interruptWith: (message, extra) => getStore()?.interruptWith(message, extra),
    edit: async (id) => (await getStore()?.edit(id)) ?? null,
    resume: (withoutPlan) => getStore()?.resume(withoutPlan),
    keepIn: (record) => getStore()?.keepIn(record),
    remove: (id) => getStore()?.remove(id),
    reorderQueued: (ids) => getStore()?.reorderQueued(ids),
    reorderSteering: (ids) => getStore()?.reorderSteering(ids),
    recallLast: () => getStore()?.recallLast() ?? null,
  };
}

export type MidTurnKeyAction = "steer" | "queue" | "recall" | "send-now" | null;

/**
 * What a composer keystroke does to mid-turn input. While a turn runs, the
 * send key does the user's follow-up choice (queue by default), and Tab queues.
 * With Enter as the send key, Cmd/Ctrl+Enter does the other one; Up in an empty composer pulls the
 * last queued follow-up back for editing. Cmd/Ctrl+Shift+Enter sends the first queued follow-up now,
 * and so does Cmd/Ctrl+Enter when the composer has nothing to send.
 */
export function midTurnKeyAction(
  key: { key: string; shiftKey: boolean; altKey: boolean; ctrlKey: boolean; metaKey: boolean },
  ctx: {
    streaming: boolean;
    draft: string;
    queuedCount: number;
    /** The composer holds files or comments without text. */
    holdsMore?: boolean;
    sendKey?: "enter" | "mod-enter";
    followUp?: "queue" | "steer";
  },
): MidTurnKeyAction {
  const hasDraft = ctx.draft.trim().length > 0;
  const command = key.metaKey || key.ctrlKey;
  const followUp = ctx.followUp ?? "queue";
  if (key.key === "Enter" && command && !key.altKey && ctx.queuedCount > 0) {
    if (key.shiftKey || (!hasDraft && !ctx.holdsMore)) return "send-now";
  }
  const commandSends = ctx.sendKey === "mod-enter";
  if (key.key === "Enter" && command && !key.altKey && !key.shiftKey && ctx.streaming && hasDraft) {
    if (commandSends) return followUp;
    return followUp === "queue" ? "steer" : "queue";
  }
  if (key.altKey || key.ctrlKey || key.metaKey || key.shiftKey) return null;
  if (key.key === "Enter" && !commandSends && ctx.streaming && hasDraft) return followUp;
  if (key.key === "Tab" && ctx.streaming && hasDraft) return "queue";
  if (key.key === "ArrowUp" && ctx.draft === "" && ctx.queuedCount > 0) return "recall";
  return null;
}

/** Append an edited follow-up to whatever is already in the draft. */
export function appendToDraft(draft: string, message: Message): Message {
  return draft.trim() ? asMessage(joinWritten([draft.replace(/\s+$/, ""), message], "\n")) : message;
}
