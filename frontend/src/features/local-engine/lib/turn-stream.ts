/**
 * Follows one turn of a chat on the local chat engine and gives its events to the chat's present reader.
 *
 * The engine streams a chat, and Skynet's screens read a turn. So this file picks the frames of one turn, adds the
 * events that only Skynet has (`conversation_meta`, `steer_applied`), and hides a lost connection. It has no value
 * imports, so a test can run it against the real engine.
 */
import type { ChatMessage, ChatSnapshot, ChatUpdate, LinkedFile } from "../types";
import type { EngineTurnInput } from "./client";

type Data = Record<string, unknown>;
interface Frame {
  readonly event: string;
  readonly data: Data;
}

/** The part of `EngineError` that this file reads. */
interface EngineFailure {
  readonly code: string;
  readonly message: string;
  readonly reason?: string;
}

/** The engine. `watch` opens the stream of a chat again by itself, and then gives a snapshot first. */
export interface EngineLink {
  call<T>(group: string, method: string, ...args: unknown[]): Promise<T>;
  watch(chatId: string, onUpdate: (update: ChatUpdate) => void, onError: (error: EngineFailure) => void): () => void;
  start(input: EngineTurnInput): Promise<string>;
}

/** Where the events of a turn go. The names and the order are those of the hosted turn stream. */
export interface TurnSink {
  readonly signal?: AbortSignal;
  onEvent(event: string, data: Data): void;
  onFollow?(): void;
  /** True before the events that happened before this client joined, false after them. */
  onReplay?(old: boolean): void;
  onReconnect?(progress: { attempt: number; maxAttempts: number } | null): void;
  /** The turn ended, and nobody can read how. */
  onGone(chatId: string, hadEvents: boolean): Promise<void> | void;
  onError(message: string, code: string): void;
}

/** The message that an edit or a new answer replaces. `text: null` is the last one. */
export interface ReplacedMessage {
  readonly text: string | null;
  /** How many earlier messages have the same text. */
  readonly occurrence: number;
  /**
   * A retry: the message that the user sees and sends again. The engine can miss it, or miss the replaced message,
   * because an earlier try failed on the way.
   */
  readonly shown?: { readonly text: string; readonly occurrence: number };
}

export type ApprovalScope = "once" | "conversation" | "always";

interface Running {
  readonly chatId: string;
  /** The account that the message asked for. */
  readonly account?: string;
  turnId: string | null;
  over: boolean;
  /** This client lost the turn, but the turn can still run. */
  lost?: boolean;
  /** Settles when the engine has the message, or refused it. */
  readonly started: Promise<unknown>;
}

const MAX_RECONNECTS = 20;
const START_TRIES = 5;
const START_WAIT_MS = 500;

export const isLost = (error: unknown): boolean => {
  const { code, reason } = error as Partial<EngineFailure>;
  return code === "disconnected" && reason !== "off" && reason !== "failed";
};

const failureOf = (error: unknown): EngineFailure => {
  const { code, message, reason } = error as Partial<EngineFailure>;
  return { code: code ?? "internal", message: message ?? String(error), ...(reason ? { reason } : {}) };
};

/** The engine gets an old chat's messages in front of the first new one. The user did not write that part. */
const EARLIER = /^<earlier_conversation>\n[\s\S]*?\n<\/earlier_conversation>\n\n/;
/** Skynet's backend puts its notes for the agent behind a message (`turn_context.py`). */
const CONTEXT = '\n\n<skynet_context id="';
/** T3 writes this line above a message of a guest. Skynet puts no notes there, so a guest who writes some cannot hide them. */
const GUEST = /^Message from guest [^\n]+, sent by the owner:\n\n/;
/** The backend puts a space in front of that line when the user wrote it (`as_user`). */
const COPIED_GUEST = /^ (?=Message from guest [^\n]+, sent by the owner:\n\n)/;
export const withoutContext = (text: string): string =>
  text.endsWith("\n</skynet_context>") && text.includes(CONTEXT) && !GUEST.test(text) ? text.slice(0, text.lastIndexOf(CONTEXT)) : text;
export const ownText = (text: string): string => withoutContext(text).replace(EARLIER, "").replace(COPIED_GUEST, "");

const TEXT_EVENTS = new Set(["message_patch", "reasoning_patch", "tool_output"]);

/** Frames with one key belong to one growing text. */
const textKey = ({ event, data }: Frame) => [event, data.parent_id ?? "", data.phase ?? "", data.id ?? ""].join("|");
const REPLY_KEY = textKey({ event: "message_patch", data: {} });
const FINAL_KEY = textKey({ event: "message_patch", data: { phase: "final" } });

/** A state such as the to-do list has no id, so its content names it. A request keeps its id in each state. */
const eventKey = ({ event, data }: Frame) =>
  `${event}|${event === "agent_request" ? JSON.stringify(data) : ""}${data.id ?? data.request_id ?? (event === "done" || event === "turn_end" ? "" : JSON.stringify(data))}`;

const grown = (text: string, { chunk, replace }: Data) =>
  (typeof replace === "number" && replace > 0 ? text.slice(0, -replace) : text) + String(chunk ?? "");

/**
 * Sends the events of one turn one time each. The frames of a snapshot can be cut in other pieces than the live ones,
 * so it compares texts by their content and other events by their id.
 */
class TurnEvents {
  private readonly texts = new Map<string, string>();
  private readonly seen = new Set<string>();
  private readonly open = new Map<string, "approval" | "question">();
  private reply = "";
  any = false;
  ended = false;
  private finished = false;

  private readonly send: (event: string, data: Data) => void;

  constructor(send: (event: string, data: Data) => void) {
    this.send = send;
  }

  /** Whether `done` or `error` came, so the reader knows how the turn ended. */
  get settled(): boolean {
    return this.finished;
  }

  live(frame: Frame): void {
    const { event, data } = frame;
    if (this.ended) return;
    this.any = true;
    this.seen.add(eventKey(frame));
    if (TEXT_EVENTS.has(event)) {
      const key = textKey(frame);
      this.texts.set(key, grown(this.texts.get(key) ?? "", data));
      if (key === REPLY_KEY || key === FINAL_KEY) this.reply = grown(this.reply, data);
      this.send(event, data);
      return;
    }
    switch (event) {
      case "pending_approval":
        this.open.set(String(data.id), "approval");
        break;
      case "user_input_request":
        this.open.set(String(data.request_id), "question");
        break;
      case "approval_resolved":
        this.open.delete(String(data.id));
        if (data.expired === true) return this.send("approval_expired", { id: data.id });
        break;
      case "user_input_resolved":
        this.open.delete(String(data.request_id));
        break;
      case "tool_start":
        // The engine can stop each subagent on its own.
        if (data.kind === "subagent") return this.send(event, { stoppable: true, ...data });
        break;
      case "done":
        this.finished = true;
        return this.send(event, { ...data, assistant_message: this.reply });
      case "error":
        this.finished = true;
        break;
      case "turn_end":
        this.ended = true;
        break;
    }
    this.send(event, data);
  }

  /** The whole turn until now. Sends only what the reader does not have. */
  replay(frames: readonly Frame[]): void {
    // A snapshot has no frame for an answered request. This must come first: nothing is sent after the end.
    const waiting = new Set(frames.map((frame) => String(frame.data.id ?? frame.data.request_id ?? "")));
    for (const [id, kind] of [...this.open]) {
      if (waiting.has(id)) continue;
      this.live(
        kind === "approval"
          ? { event: "approval_resolved", data: { id, expired: true } }
          : { event: "user_input_resolved", data: { request_id: id, expired: true } },
      );
    }
    const whole = new Map<string, string>();
    const last = new Map<string, Frame>();
    for (const frame of frames) {
      if (!TEXT_EVENTS.has(frame.event)) continue;
      const key = textKey(frame);
      whole.set(key, grown(whole.get(key) ?? "", frame.data));
      last.set(key, frame);
    }
    const had = new Map(this.texts);
    const now = new Map<string, string>();
    for (const frame of frames) {
      if (!TEXT_EVENTS.has(frame.event)) {
        // A goal can go back to an old state, so its newest state always counts.
        if (frame.event === "goal_update" || !this.seen.has(eventKey(frame))) this.live(frame);
        continue;
      }
      const key = textKey(frame);
      const before = had.get(key) ?? "";
      if (!before) {
        this.live(frame);
        continue;
      }
      const total = whole.get(key)!;
      const text = grown(now.get(key) ?? "", frame.data);
      now.set(key, text);
      const sent = this.texts.get(key)!;
      if (total.startsWith(before)) {
        if (text.length > sent.length && text.startsWith(sent) && total.startsWith(text)) {
          this.live({ event: frame.event, data: { ...frame.data, chunk: text.slice(sent.length), replace: undefined } });
        }
      } else if (frame === last.get(key) && frame.event !== "tool_output") {
        // The reader can cut text of a message, but not the output of a tool, which the engine shortens.
        this.live({ event: frame.event, data: { ...frame.data, chunk: total, replace: before.length } });
      }
    }
  }
}

export function createEngineTurns(link: EngineLink) {
  const running = new Map<string, Running>();
  /** The chat of each open approval, question and running subagent: the cards know only the id. */
  const chatOf = new Map<string, string>();
  /** The ids of the questions that take more than one answer, by request. */
  const manyOf = new Map<string, ReadonlySet<string>>();

  function remember(chatId: string, event: string, data: Data): void {
    if (event === "pending_approval" || (event === "tool_start" && data.kind === "subagent")) {
      chatOf.set(String(data.id), chatId);
    } else if (event === "user_input_request") {
      chatOf.set(String(data.request_id), chatId);
      const questions = (data.questions ?? []) as ReadonlyArray<{ id: string; multi_select?: boolean }>;
      manyOf.set(String(data.request_id), new Set(questions.filter((each) => each.multi_select).map((each) => each.id)));
    }
  }

  /** Reads a turn to its end. `messageId` names a turn that this client starts, `turnId` one that runs already. */
  function follow(entry: Running, messageId: string | null, sink: TurnSink): Promise<void> {
    const { chatId } = entry;
    const joined = messageId === null;
    return new Promise<void>((resolve) => {
      let stop = () => {};
      let failures = 0;
      let title: string | null = null;
      let wasActive = false;
      let first = true;
      const early: Array<{ turnId: string; frame: Frame }> = [];
      const asked = new Set<string>();
      const messages = new Set<string>(messageId ? [messageId] : []);
      const events = new TurnEvents((event, data) => {
        remember(chatId, event, data);
        sink.onEvent(event, data);
      });

      const finish = () => {
        if (entry.over) return;
        entry.over = true;
        stop();
        sink.signal?.removeEventListener("abort", finish);
        resolve();
      };
      const fail = (error: EngineFailure) => {
        if (entry.over) return;
        if (!events.settled) sink.onError(error.message, error.code);
        finish();
      };
      const gone = async () => {
        if (entry.over) return;
        entry.over = true;
        stop();
        sink.signal?.removeEventListener("abort", finish);
        if (!events.settled && !sink.signal?.aborted) await sink.onGone(chatId, events.any);
        resolve();
      };
      const checkEnd = () => {
        if (!events.ended) return;
        if (events.settled) finish();
        else void gone();
      };
      const live = (frame: Frame) => {
        if (entry.over) return;
        events.live(frame);
        checkEnd();
      };

      const take = (turnId: string, { title: chatTitle, model, updatedAt }: ChatSnapshot["chat"]) => {
        entry.turnId = turnId;
        if (!joined) {
          sink.onEvent("conversation_meta", {
            conversation_id: chatId,
            turn_id: turnId,
            title: chatTitle,
            // With a saved time, the chat on view reads again when work that the turn left running ends.
            updated_at: updatedAt,
          });
        }
        // The engine left an account at its limit before it started the turn.
        if (entry.account && model.account !== entry.account) {
          sink.onEvent("account_switched", { from: entry.account, to: model.account });
        }
        for (const each of early.splice(0)) if (each.turnId === turnId) live(each.frame);
      };

      /** Reads the chat to learn which turn has the message: the live updates do not carry it. */
      const find = async (turnId: string) => {
        if (asked.has(turnId)) return;
        asked.add(turnId);
        try {
          const snapshot = await link.call<ChatSnapshot>("threads", "get", chatId);
          if (entry.over || entry.turnId) return;
          const mine = snapshot.messages.find((message) => message.id === messageId);
          if (mine?.turnId) take(mine.turnId, snapshot.chat);
          // The message came later than this read, so the next update asks again.
          else asked.delete(turnId);
        } catch {
          asked.delete(turnId);
        }
      };

      const readChat = (snapshot: Omit<ChatSnapshot, "messages">) => {
        const next = snapshot.chat.title;
        if (title !== null && next && next !== title) {
          sink.onEvent("conversation_title", { conversation_id: chatId, title: next, cut_title: title });
        }
        title = next;
        const active = snapshot.activeTurnId;
        if (!entry.turnId) {
          if (active) void find(active);
          return;
        }
        if (active === entry.turnId) wasActive = true;
        else if (wasActive && !events.ended) void recheck();
      };

      /** The turn is not active any more, and its end did not come. The chat itself knows how it ended. */
      const recheck = async () => {
        wasActive = false;
        try {
          readSnapshot(await link.call<ChatSnapshot>("threads", "get", chatId));
        } catch {
          // The checks below see a turn without an end.
        }
        if (!entry.over && !events.ended) await gone();
      };

      const readSnapshot = (snapshot: ChatSnapshot) => {
        if (entry.over) return;
        const mine = messageId ? snapshot.messages.find((message) => message.id === messageId) : undefined;
        if (!entry.turnId && mine?.turnId) take(mine.turnId, snapshot.chat);
        if (!entry.turnId) return readChat(snapshot);
        const ofTurn = snapshot.messages.filter((message: ChatMessage) => message.turnId === entry.turnId);
        if (joined && first) {
          if (snapshot.activeTurnId !== entry.turnId) return void gone();
          const own = ofTurn.find((message) => message.role === "user");
          if (own) messages.add(own.id);
          sink.onFollow?.();
          sink.onReplay?.(true);
        }
        events.replay(ofTurn.flatMap((message) => message.frames as readonly Frame[]));
        for (const { id, role, text } of ofTurn) {
          // The engine writes the answer of a form as a message, and the form's card shows it already.
          if (role !== "user" || messages.has(id) || id.startsWith("async-answer:")) continue;
          messages.add(id);
          sink.onEvent("steer_applied", { ids: [id], text: ownText(text) });
        }
        if (joined && first) sink.onReplay?.(false);
        first = false;
        checkEnd();
        if (!entry.over) readChat(snapshot);
      };

      const noticed = (attempt: number) => {
        if (attempt > MAX_RECONNECTS) {
          entry.lost = true;
          return fail({ code: "connection_lost", message: "" });
        }
        sink.onReconnect?.({ attempt, maxAttempts: MAX_RECONNECTS });
      };

      if (sink.signal?.aborted) return finish();
      sink.signal?.addEventListener("abort", finish);
      stop = link.watch(
        chatId,
        (update) => {
          if (entry.over) return;
          if (update.type === "connection") {
            if (update.state !== "connected") noticed((failures += 1));
            return;
          }
          if (update.type === "error") {
            if (!isLost(update.error)) fail(update.error);
            return;
          }
          if (failures) {
            failures = 0;
            sink.onReconnect?.(null);
          }
          if (update.type === "snapshot") readSnapshot(update.snapshot);
          else if (update.type === "chat") readChat(update.snapshot);
          else if (entry.turnId) {
            if (update.turnId === entry.turnId) live(update.frame as Frame);
          } else if (update.turnId) {
            early.push({ turnId: update.turnId, frame: update.frame as Frame });
            void find(update.turnId);
          }
        },
        (error) => {
          if (entry.over) return;
          if (isLost(error)) noticed((failures += 1));
          else fail(failureOf(error));
        },
      );
      // `watch` can answer before it returns.
      if (entry.over) stop();
    });
  }

  /** Does the work again when the connection to the engine was lost. */
  async function again<T>(work: () => Promise<T>): Promise<T> {
    for (let attempt = 1; ; attempt += 1) {
      try {
        return await work();
      } catch (error) {
        if (!isLost(error) || attempt === START_TRIES) throw error;
        await new Promise((resolve) => setTimeout(resolve, START_WAIT_MS * attempt));
      }
    }
  }

  /** Sends a message. The engine keeps one message per id, so it is safe to send it again after a lost answer. */
  const send = (input: EngineTurnInput): Promise<string> => again(() => link.start(input));

  /** Takes the chat back to the point before a message, so that a new one replaces it. The files stay as they are. */
  async function rewindBefore(chatId: string, messageId: string, replaced: ReplacedMessage): Promise<void> {
    let snapshot: ChatSnapshot;
    try {
      snapshot = await link.call<ChatSnapshot>("threads", "get", chatId);
      while (snapshot.hasEarlier) {
        const { length } = snapshot.messages;
        snapshot = await link.call<ChatSnapshot>("threads", "loadEarlier", chatId);
        if (snapshot.messages.length <= length) break;
      }
    } catch (error) {
      // The engine never got the chat, for example because the first message failed.
      if (failureOf(error).code === "not_found") return;
      throw error;
    }
    const asked = snapshot.messages.filter((message) => message.role === "user" && message.turnId);
    const last = asked.at(-1);
    const withText = (text: string) => asked.filter((message) => ownText(message.text) === text);
    const { shown } = replaced;
    let target = replaced.text === null ? undefined : withText(replaced.text)[replaced.occurrence];
    if (shown) {
      if (asked.some((message) => message.id === messageId)) return;
      const held = withText(shown.text);
      // Without the shown message, the last turn is an older one that stays.
      if (!target && (held.length <= shown.occurrence || held.at(-1)?.turnId !== last?.turnId)) return;
    }
    if (!target && (shown || replaced.text === null)) target = asked.find((message) => message.turnId === last?.turnId);
    if (!target) {
      if (replaced.text === null) return;
      throw failureOf({ code: "not_found", message: "This message is not in the chat any more." });
    }
    const before = asked.findLast((message, index) => index < asked.findIndex((each) => each.turnId === target.turnId));
    const points = await link.call<ReadonlyArray<{ id: string; turnId: string | null; turnNumber: number }>>("checkpoints", "list", chatId);
    const point = points.find((each) => (before ? each.turnId === before.turnId : each.turnNumber === 0));
    try {
      if (!point) throw { code: "refused", reason: "no_checkpoint", message: "The chat cannot go back to this message." };
      await link.call<void>("checkpoints", "rewind", chatId, { checkpointId: point.id, restoreFiles: false });
    } catch (error) {
      const { reason } = failureOf(error);
      // The last turn failed before the CLI answered: there is nothing to take back, so the message goes again.
      const nothing = reason === "nothing_after" || reason === "no_session" || reason === "no_checkpoint";
      const answered = snapshot.messages.some((message) => message.turnId === target.turnId && message.frames.some((frame) => frame.event === "done"));
      if (nothing && target.turnId === last?.turnId && !answered) return;
      throw error;
    }
  }

  /** A message into the running turn. It keeps the account, model and options of that turn. */
  const nextMessage = (
    { chat }: ChatSnapshot,
    messageId: string,
    text: string,
    attachments: NonNullable<EngineTurnInput["attachments"]>,
  ): EngineTurnInput => ({
    chatId: chat.id,
    messageId,
    text,
    model: chat.model,
    permissionMode: chat.permissionMode,
    interactionMode: chat.interactionMode,
    folder: "",
    title: chat.title,
    delivery: "steer",
    ...(attachments.length ? { attachments } : {}),
  });

  /** The turn of a steer key, when it still runs and the engine has its message. */
  async function runningTurn(steerKey: string): Promise<Running | null> {
    const entry = running.get(steerKey);
    if (!entry) return null;
    await entry.started.catch(() => {});
    return entry;
  }

  return {
    /**
     * Sends a message and follows its turn. `steerKey` names the turn for `stop` and `steer`. `isNew` tells that the
     * message starts the chat, so its first title is the title of the message.
     */
    async run(
      steerKey: string,
      input: EngineTurnInput,
      sink: TurnSink,
      { isNew = false, replaced = null }: { isNew?: boolean; replaced?: ReplacedMessage | null } = {},
    ): Promise<void> {
      const started = (async () => {
        if (replaced) {
          await rewindBefore(input.chatId, input.messageId, replaced).catch((error: unknown) => {
            if (isLost(error)) throw error;
            // The engine's text is technical. The code tells the screen which text to show.
            const { reason, message } = failureOf(error);
            throw { code: reason === "running" ? "edit_running" : "edit_refused", message };
          });
        }
        await send(input);
      })();
      const entry: Running = { chatId: input.chatId, account: input.model.account, turnId: null, over: false, started };
      running.set(steerKey, entry);
      try {
        await started;
      } catch (error) {
        running.delete(steerKey);
        const { message, code } = failureOf(error);
        if (!sink.signal?.aborted) sink.onError(message, code);
        return;
      }
      if (isNew) sink.onEvent("conversation_meta", { conversation_id: input.chatId, title: input.title });
      await follow(entry, input.messageId, sink);
      // A reader that left does not end the turn, so `stop` must still find it.
      if (!sink.signal?.aborted && !entry.lost) running.delete(steerKey);
    },

    /** Follows a turn that runs already, from its first event. */
    async join(steerKey: string, chatId: string, turnId: string, sink: TurnSink): Promise<void> {
      const entry: Running = { chatId, turnId, over: false, started: Promise.resolve() };
      running.set(steerKey, entry);
      await follow(entry, null, sink);
      if (!sink.signal?.aborted && !entry.lost) running.delete(steerKey);
    },

    has: (steerKey: string) => running.has(steerKey),

    /** Stops the turn of a steer key. A message that is still on its way arrives first. */
    async stop(steerKey: string): Promise<void> {
      const entry = await runningTurn(steerKey);
      if (!entry) return;
      await again(() => link.call<void>("turns", "stop", entry.chatId));
      running.delete(steerKey);
    },

    /** Sends a message into the running turn. Null when the turn does not take it any more. */
    async steer(
      steerKey: string,
      messageId: string,
      text: string,
      attachments: NonNullable<EngineTurnInput["attachments"]> = [],
    ): Promise<string | null> {
      const entry = await runningTurn(steerKey);
      if (!entry || entry.over) return null;
      const chat = await link.call<ChatSnapshot>("threads", "get", entry.chatId);
      // Without a running turn the engine would start a new one, which the chat does not follow.
      if (!chat.activeTurnId || (entry.turnId && chat.activeTurnId !== entry.turnId) || chat.steer !== true) return null;
      // T3 stops the turn for files that its CLI cannot take in it, so such a message must not go.
      if (attachments.length && !chat.steerFiles)
        throw Object.assign(new Error("This CLI takes no files during a turn."), { code: "unsupported" });
      await send(nextMessage(chat, messageId, text, attachments));
      return messageId;
    },

    /** Puts a message in the chat's queue. False when `open` says that it must not go any more. */
    async queue(input: EngineTurnInput, open: () => boolean): Promise<boolean> {
      let lost: unknown = null;
      return again(async () => {
        if (!open()) {
          // The lost request can have reached the engine.
          if (lost) throw lost;
          return false;
        }
        try {
          await link.start({ ...input, delivery: "queue" });
          return true;
        } catch (error) {
          lost = error;
          throw error;
        }
      });
    },

    /** Whether the chat works or has messages in its queue that go by themselves. */
    async waits(chatId: string): Promise<boolean> {
      const chat = await link.call<ChatSnapshot>("threads", "get", chatId);
      return chat.activeTurnId !== null || chat.queued.some(({ held }) => !held);
    },

    chatOf: (id: string) => chatOf.get(id) ?? null,

    /** Answers an approval. False when it does not wait any more. */
    async approve(id: string, approved: boolean, scope: ApprovalScope, note?: string): Promise<boolean> {
      const chatId = chatOf.get(id);
      if (!chatId) return false;
      const allow = { once: "accept", conversation: "accept_for_session", always: "accept_always" } as const;
      const decision = approved ? allow[scope] : "decline";
      const answer = (feedback?: string) =>
        link.call<void>("approvals", "answerApproval", chatId, { requestId: id, decision, ...(feedback ? { feedback } : {}) });
      try {
        await answer(note).catch((error: unknown) => {
          // This CLI takes no note with a refusal. The refusal itself must still arrive.
          if (!note || failureOf(error).code !== "unsupported") throw error;
          return answer();
        });
        return true;
      } catch (error) {
        const { code } = failureOf(error);
        if (code === "not_found" || code === "refused") return false;
        throw error;
      }
    },

    /** Answers a question form, with the files of each question. An empty answer to all of it closes the form. */
    async answer(
      requestId: string,
      answers: Readonly<Record<string, readonly string[]>>,
      files: Readonly<Record<string, NonNullable<EngineTurnInput["attachments"]>>> = {},
      uploads?: Readonly<Record<string, readonly LinkedFile[]>>,
    ): Promise<"sent" | "gone" | "failed"> {
      const chatId = chatOf.get(requestId);
      if (!chatId) return "gone";
      const many = manyOf.get(requestId);
      const given = Object.entries(answers).filter(([, values]) => values.length > 0);
      try {
        const attachments = Object.fromEntries(Object.entries(files).filter(([, own]) => own.length > 0));
        const withFiles = Object.keys(attachments).length > 0;
        if (given.length === 0 && !withFiles && !uploads) await link.call<void>("approvals", "dismissQuestion", chatId, requestId);
        else {
          const body = Object.fromEntries(
            given.map(([id, values]) => [id, many?.has(id) ? [...values] : values.join(", ")]),
          );
          await link.call<void>("approvals", "answerQuestion", chatId, {
            requestId,
            answers: body,
            ...(withFiles ? { attachments } : {}),
            ...(uploads ? { uploads } : {}),
          });
        }
        return "sent";
      } catch (error) {
        const { code } = failureOf(error);
        return code === "not_found" || code === "refused" ? "gone" : "failed";
      }
    },

    /** Stops one subagent of a chat. */
    async stopSubagent(id: string, chatId: string): Promise<"cancelled" | "ended" | "failed"> {
      try {
        await link.call<void>("turns", "stopSubagent", chatId, id);
        return "cancelled";
      } catch (error) {
        const { code } = failureOf(error);
        return code === "not_found" || code === "refused" ? "ended" : "failed";
      }
    },
  };
}
