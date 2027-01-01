/**
 * Decides what a screen reader hears from the open chat, and when.
 *
 * A chat that opens is silent: only what changes after that is told. Steps come fast, so a step
 * waits until the reader had time for the last text, and a newer step takes the place of one that
 * waits. A status and the agent's messages are never dropped.
 */

import type { Announcements } from "../types";
import type { ChatMoment } from "./chat-moment";

const GAP_MS = 2000;
const HOLD_MAX_MS = 15_000;
const HOLD_PER_CHARACTER_MS = 50;
const MESSAGE_MAX = 2000;
const STEP_MAX = 120;

export interface AnnouncerTexts {
  status: (state: ChatMoment["state"]) => string | null;
  thinking: () => string;
  /** Said after a message that was cut. */
  more: () => string;
}

export interface Announcer {
  update: (moment: ChatMoment | null, level: Announcements) => void;
  dispose: () => void;
}

const isLive = (state: ChatMoment["state"]) =>
  state === "working" || state === "approval" || state === "input";

/** Texts one after the other, each ending as a sentence so the reader pauses. */
const join = (texts: string[]) =>
  texts.map((text, i) => (i < texts.length - 1 && !/[.!?…:。！？]$/u.test(text) ? `${text}.` : text)).join(" ");

export function createAnnouncer(say: (text: string) => void, texts: AnnouncerTexts): Announcer {
  let last: ChatMoment | null = null;
  let level: Announcements | null = null;
  const told = new Set<string>();
  let quietUntil = 0;
  let waiting: string | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;

  const dropWaiting = () => {
    clearTimeout(timer);
    timer = undefined;
    waiting = null;
  };
  const speak = (text: string) => {
    dropWaiting();
    quietUntil =
      Date.now() + Math.min(HOLD_MAX_MS, Math.max(GAP_MS, text.length * HOLD_PER_CHARACTER_MS));
    say(text);
  };
  /** The ids that were not told yet. All of them count as told from now on. */
  const fresh = <T extends { id: string }>(kind: string, items: T[]) =>
    items.filter(({ id }) => {
      const key = `${kind}:${id}`;
      if (told.has(key)) return false;
      told.add(key);
      return true;
    });
  const cut = (text: string) =>
    text.length > MESSAGE_MAX ? join([`${text.slice(0, MESSAGE_MAX).trimEnd()}…`, texts.more()]) : text;

  return {
    update(moment, nextLevel) {
      const before = last;
      const sameLevel = level === nextLevel;
      last = moment;
      level = nextLevel;
      if (!moment) {
        dropWaiting();
        told.clear();
        return;
      }
      const opened = before?.chat !== moment.chat;
      if (opened) told.clear();
      const messages = fresh("message", moment.messages);
      const steps = fresh("step", moment.steps);
      if (opened || !before) {
        dropWaiting();
        return;
      }

      const live = isLive(moment.state);
      const said: string[] = [];
      if (sameLevel && live && nextLevel !== "status") {
        said.push(...messages.map(({ text }) => cut(text)));
      }
      const changed =
        moment.state !== before.state || (live && moment.request !== null && moment.request !== before.request);
      // A chat that was not running did not end now, whatever its last turn says.
      if (changed && (live || isLive(before.state))) {
        const status = texts.status(moment.state);
        if (status) said.push(status);
      }
      if (said.length > 0) speak(join(said));

      if (!live || !sameLevel || nextLevel !== "everything") {
        dropWaiting();
        return;
      }
      const step = steps.at(-1);
      if (!step) return;
      const label = step.label ?? texts.thinking();
      waiting = label.length > STEP_MAX ? `${label.slice(0, STEP_MAX - 1).trimEnd()}…` : label;
      const wait = quietUntil - Date.now();
      if (wait <= 0) speak(waiting);
      else timer ??= setTimeout(() => waiting !== null && speak(waiting), wait);
    },
    dispose: dropWaiting,
  };
}
