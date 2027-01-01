/**
 * Turns the pointer and the keys of this window into the input of a page that the engine's browser shows as a picture.
 * It sends nothing by itself while the user does not control the page.
 */
import type { BrowserPageInput } from "@/features/local-engine/types";

type Mouse = Extract<BrowserPageInput, { type: "mouse" }>;
type Wheel = Extract<BrowserPageInput, { type: "wheel" }>;
type Button = Mouse["button"];
type HeldKey = { key: string; code: string; keyCode: number };

/** A picture keeps its shape inside its box, so the box can have free strips. */
export interface PagePlace {
  box: { left: number; top: number; width: number; height: number };
  picture: { width: number; height: number };
  page: { width: number; height: number };
}

interface Modified {
  altKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
}

export interface PointerInput extends Modified {
  type: string;
  pointerId: number;
  pointerType: string;
  isPrimary: boolean;
  clientX: number;
  clientY: number;
  button: number;
  buttons: number;
  timeStamp: number;
}

export interface KeyInput extends Modified {
  key: string;
  code: string;
  keyCode: number;
}

/** An empty field tells nothing about Backspace, so it always holds this character. */
export const KEY_FIELD_TEXT = "\u200b";

const MULTI_CLICK_MS = 500;
const MULTI_CLICK_PX = 4;
const TAP_PX = 8;
const WHEEL_LINE_PX = 16;
/** A second tap near the last one knows at once whether the place takes text. */
const PROBE_MS = 10_000;
const PROBE_PX = 24;
const CTRL = 2;
/** Left, right and middle, as `buttons` counts them. */
const BITS = [1, 2, 4];

const KEYS = {
  Backspace: { key: "Backspace", code: "Backspace", keyCode: 8 },
  Delete: { key: "Delete", code: "Delete", keyCode: 46 },
  copy: { key: "c", code: "KeyC", keyCode: 67 },
  cut: { key: "x", code: "KeyX", keyCode: 88 },
} as const;

const buttonOf = (button: number): Button => (["left", "middle", "right"] as const)[button] ?? "none";
const downButton = (buttons: number): Button =>
  buttons & 1 ? "left" : buttons & 2 ? "right" : buttons & 4 ? "middle" : "none";
const modifiersOf = (event: Modified) =>
  (event.altKey ? 1 : 0) + (event.ctrlKey ? CTRL : 0) + (event.metaKey ? 4 : 0) + (event.shiftKey ? 8 : 0);

/** The place on the page, or null outside the picture. `clamp` keeps a drag that leaves the picture. */
export function pagePoint({ box, picture, page }: PagePlace, clientX: number, clientY: number, clamp: boolean) {
  const fit = Math.min(box.width / picture.width, box.height / picture.height);
  const width = picture.width * fit;
  const height = picture.height * fit;
  if (!(width > 0 && height > 0)) return null;
  const scale = page.width / width;
  const x = (clientX - box.left - (box.width - width) / 2) * scale;
  const y = (clientY - box.top - (box.height - height) / 2) * (page.height / height);
  if (!clamp && (x < 0 || y < 0 || x > page.width || y > page.height)) return null;
  return {
    x: Math.min(Math.max(x, 0), page.width),
    y: Math.min(Math.max(y, 0), page.height),
    scale,
  };
}

/** A new picture size restarts the pictures, so a little smaller box keeps the old size. */
export function pictureSize(old: { width: number; height: number } | null, width: number, height: number) {
  const side = (was: number | undefined, now: number) =>
    was === undefined || now > was || now <= was * 0.85 ? now : was;
  return { width: side(old?.width, width), height: side(old?.height, height) };
}

export function createPageInput({
  place,
  send,
  later,
  keyboard,
}: {
  /** Null while the user cannot act on the page. */
  place: () => PagePlace | null;
  send: (input: BrowserPageInput) => void;
  /** Runs the function at the next picture of the screen. */
  later: (run: () => void) => void;
  /** Opens or closes the keyboard of a phone. */
  keyboard: (open: boolean) => void;
}) {
  let move: Mouse | null = null;
  let wheel: Wheel | null = null;
  let waiting = false;
  let buttons = 0;
  let clicks: Partial<Record<Button, number>> = {};
  let lastClick: { button: Button; x: number; y: number; time: number; count: number } | null = null;
  let lastPoint = { x: 0, y: 0 };
  let touch: { id: number; startX: number; startY: number; x: number; y: number; onPage: boolean; panning: boolean } | null = null;
  let probe: { x: number; y: number; editable: boolean | null; answered: boolean; tapped: boolean } | null = null;
  let lastProbe: { x: number; y: number; editable: boolean; at: number } | null = null;
  const held = new Map<string, HeldKey>();
  /** The key went to the page already, so the change that it makes in the field is not new text. */
  let keySent = false;

  const at = (x: number, y: number, clamp: boolean) => {
    const now = place();
    return now && pagePoint(now, x, y, clamp);
  };
  const flush = () => {
    const pending = [move, wheel];
    move = wheel = null;
    for (const input of pending) if (input) send(input);
  };
  const soon = () => {
    if (waiting) return;
    waiting = true;
    later(() => {
      waiting = false;
      flush();
    });
  };
  const addWheel = (point: { x: number; y: number }, deltaX: number, deltaY: number, modifiers: number) => {
    wheel = {
      type: "wheel",
      x: point.x,
      y: point.y,
      deltaX: (wheel?.deltaX ?? 0) + deltaX,
      deltaY: (wheel?.deltaY ?? 0) + deltaY,
      modifiers,
    };
    soon();
  };
  const countClick = (button: Button, x: number, y: number, time: number) => {
    const again =
      lastClick?.button === button &&
      time - lastClick.time < MULTI_CLICK_MS &&
      Math.hypot(x - lastClick.x, y - lastClick.y) < MULTI_CLICK_PX;
    lastClick = { button, x, y, time, count: again && lastClick ? lastClick.count + 1 : 1 };
    return lastClick.count;
  };
  const press = (name: keyof typeof KEYS, modifiers = 0) => {
    send({ type: "key", action: "down", ...KEYS[name], modifiers });
    send({ type: "key", action: "up", ...KEYS[name], modifiers });
  };

  function onTouch(event: PointerInput): void {
    const { type, pointerId, clientX, clientY } = event;
    const point = at(clientX, clientY, type === "pointermove");
    if (type === "pointerdown") {
      if (!event.isPrimary) return;
      touch = { id: pointerId, startX: clientX, startY: clientY, x: clientX, y: clientY, onPage: point !== null, panning: false };
      probe = null;
      if (!point) return;
      const near =
        lastProbe &&
        event.timeStamp - lastProbe.at < PROBE_MS &&
        Math.hypot(point.x - lastProbe.x, point.y - lastProbe.y) < PROBE_PX;
      probe = { x: point.x, y: point.y, editable: near && lastProbe ? lastProbe.editable : null, answered: false, tapped: false };
      send({ type: "probe", x: point.x, y: point.y });
      return;
    }
    if (touch?.id !== pointerId) return;
    const moved = Math.hypot(clientX - touch.startX, clientY - touch.startY) >= TAP_PX;
    if (type === "pointermove") {
      if (!touch.panning && !moved) return;
      touch.panning = true;
      if (point) addWheel(point, (touch.x - clientX) * point.scale, (touch.y - clientY) * point.scale, 0);
      touch.x = clientX;
      touch.y = clientY;
      return;
    }
    const tap = !touch.panning && !moved && touch.onPage && point;
    touch = null;
    if (!tap) {
      probe = null;
      return;
    }
    // A phone opens its keyboard only during the tap itself, so a known answer counts at once.
    if (probe && probe.editable !== null) keyboard(probe.editable);
    if (probe && !probe.answered) probe.tapped = true;
    else probe = null;
    flush();
    const clickCount = countClick("left", clientX, clientY, event.timeStamp);
    const where = { type: "mouse", x: tap.x, y: tap.y, modifiers: 0 } as const;
    send({ ...where, action: "move", button: "none", buttons: 0, clickCount: 0 });
    send({ ...where, action: "down", button: "left", buttons: 1, clickCount });
    send({ ...where, action: "up", button: "left", buttons: 0, clickCount });
  }

  function pointer(event: PointerInput): void {
    // The side buttons of a mouse go back and forward.
    if (event.button > 2 || !place()) return;
    const { type, clientX, clientY } = event;
    const cancelled = type === "pointercancel";
    if (cancelled && touch?.id === event.pointerId) {
      touch = probe = null;
      return;
    }
    if (event.pointerType === "touch" && !cancelled) return onTouch(event);
    const before = buttons;
    const ends = cancelled || type === "pointerup";
    if (ends && before === 0) return;
    const now = cancelled ? 0 : event.buttons & 7;
    const point = at(clientX, clientY, type !== "pointerdown" && (ends || before !== 0 || now !== 0));
    if (ends) buttons = now;
    if (!point) return;
    lastPoint = { x: point.x, y: point.y };
    const where = { type: "mouse", ...lastPoint, modifiers: modifiersOf(event) } as const;
    const change = (action: "down" | "up", button: Button, all: number) => {
      if (action === "down") clicks[button] = countClick(button, clientX, clientY, event.timeStamp);
      send({ ...where, action, button, buttons: all, clickCount: clicks[button] ?? 1 });
    };
    if (type === "pointerdown") {
      flush();
      buttons = now;
      return change("down", buttonOf(event.button), now);
    }
    if (type === "pointerup") {
      flush();
      return change("up", buttonOf(event.button), now);
    }
    // A second button that goes down or up during a drag arrives as a move.
    if (before !== 0 && before !== now) {
      flush();
      let all = before;
      for (const bit of BITS) {
        if (!((before ^ now) & bit)) continue;
        all ^= bit;
        change(now & bit ? "down" : "up", downButton(bit), all);
      }
      buttons = now;
    }
    if (cancelled) return;
    move = { ...where, action: "move", button: downButton(now), buttons: now, clickCount: 0 };
    soon();
  }

  return {
    pointer,
    /** True when the page takes the wheel. */
    wheel(event: Modified & { clientX: number; clientY: number; deltaX: number; deltaY: number; deltaMode: number }): boolean {
      const now = place();
      const point = now && pagePoint(now, event.clientX, event.clientY, false);
      if (!point) return false;
      const unit = event.deltaMode === 1 ? WHEEL_LINE_PX : event.deltaMode === 2 ? now.page.height : 1;
      addWheel(point, event.deltaX * unit, event.deltaY * unit, modifiersOf(event));
      return true;
    },
    /** True when the page takes the key, so this window must not act on it too. */
    key(action: "down" | "up", event: KeyInput): boolean {
      keySent = false;
      // An input method or a phone keyboard: the text comes from the field.
      if (!place() || event.keyCode === 229 || event.key === "Process" || event.key === "Unidentified") return false;
      const shortcut = event.ctrlKey || event.metaKey;
      // The paste itself brings the text.
      if ((shortcut && event.key.toLowerCase() === "v") || (event.shiftKey && event.key === "Insert")) return false;
      const text = shortcut ? undefined : event.key === "Enter" ? "\r" : [...event.key].length === 1 ? event.key : undefined;
      const { key, code, keyCode } = event;
      if (action === "down") held.set(code || key, { key, code, keyCode });
      else held.delete(code || key);
      send({
        type: "key",
        action,
        key,
        code,
        keyCode,
        ...(action === "down" && text !== undefined ? { text } : {}),
        modifiers: modifiersOf(event),
      });
      keySent = action === "down" && !shortcut && (text !== undefined || key === "Backspace" || key === "Delete");
      // The page copies by itself, and the other shortcuts stay with the app.
      const copies =
        event.ctrlKey !== event.metaKey && !event.altKey && !event.shiftKey && ["c", "x"].includes(key.toLowerCase());
      return !shortcut || copies;
    },
    /** The field changed by something else than a key of the page: a phone keyboard, an input method or a paste. */
    field(value: string, inputType: string): void {
      if (keySent) keySent = false;
      else if (!place()) return;
      else if (inputType === "deleteContentBackward") press("Backspace");
      else if (inputType === "deleteContentForward") press("Delete");
      else {
        const text = value.replace(KEY_FIELD_TEXT, "");
        if (text) send({ type: "text", text });
      }
    },
    /** The Copy and Cut of a menu press no key. */
    clipboard(what: "copy" | "cut"): void {
      if (place()) press(what, CTRL);
    },
    probed(answer: { x: number; y: number; editable: boolean }, time: number): void {
      lastProbe = { ...answer, at: time };
      if (probe?.x !== answer.x || probe.y !== answer.y) return;
      probe.editable = answer.editable;
      probe.answered = true;
      if (!probe.tapped) return;
      probe = null;
      keyboard(answer.editable);
    },
    /** Lets go of each key that is down: this window hears no more of them. */
    releaseKeys(): void {
      if (place()) for (const key of held.values()) send({ type: "key", action: "up", ...key, modifiers: 0 });
      held.clear();
    },
    /** Lets go of the mouse buttons too. */
    release(): void {
      flush();
      if (place()) {
        for (const bit of BITS) {
          if (!(buttons & bit)) continue;
          buttons ^= bit;
          const button = downButton(bit);
          send({ type: "mouse", action: "up", ...lastPoint, button, buttons, clickCount: clicks[button] ?? 1, modifiers: 0 });
        }
      }
      this.releaseKeys();
    },
    /** Forgets all: the user does not control the page any more. */
    clear(): void {
      move = wheel = null;
      buttons = 0;
      clicks = {};
      lastClick = touch = probe = lastProbe = null;
      held.clear();
      keySent = false;
    },
  };
}
