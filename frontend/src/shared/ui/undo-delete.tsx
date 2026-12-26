"use client";

import * as React from "react";
import { flushSync } from "react-dom";
import { FocusScope } from "radix-ui/internal";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";

/**
 * Delete with Undo: the row goes at once, and the request goes out only when the
 * message closes. The page holds the delete in memory, so a page that closes or
 * reloads first deletes nothing, and the row shows again on the next load.
 */

// As long as the other toast in the app that asks for a decision.
const UNDO_MS = 8000;
const TICK_MS = 200;
// A hidden tab still ticks about once a second. A longer gap means that the computer or the page slept.
const SLEEP_MS = 5000;
// The time in which systems count a second press as a double-click.
const DOUBLE_CLICK_MS = 500;
let lastPress = -Infinity;

const UNDO_CLASS = cn(
  // An open dialog turns off the pointer for the page behind it.
  "pointer-events-auto text-sm !py-3 !px-4 data-[in=false]:pointer-events-none",
  // The clock moves the bar in equal steps.
  "[&_[role=progressbar]]:ease-linear!",
);

interface HeldDelete {
  /** "saving": a save in its place runs, so the clock and the request wait. */
  state: "waiting" | "saving" | "sending" | "done";
  /** Close the message. */
  close: () => void;
  /** Close the message and send the request, once. */
  end: () => void;
  /** The user closed the message during a save. */
  closed?: boolean;
  /** Settles when the request ends; set while it runs. */
  sent?: Promise<void>;
}

// A done delete stays here, so a list read from before the request does not bring its row back.
const held = new Map<string, HeldDelete>();
let ids: ReadonlySet<string> = new Set();
const listeners = new Set<() => void>();

function publish(): void {
  ids = new Set(held.keys());
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

const heldNow = () => ids;

/** The ids of the rows to leave out of a list: deleted here, on the server or not yet. */
export function useHeldDeletes(): ReadonlySet<string> {
  return React.useSyncExternalStore(subscribe, heldNow, heldNow);
}

/** Whether the delete still stands: a request in more than one step checks it between the steps. */
export function isDeleteHeld(id: string): boolean {
  return held.has(id);
}

/** Take a delete back: its row shows again, and a request that did not go out never does. */
export function cancelDelete(id: string): void {
  const entry = held.get(id);
  if (!entry) return;
  held.delete(id);
  publish();
  entry.close();
}

/** Take back every delete, for another account in the same page. */
export function cancelHeldDeletes(): void {
  for (const id of [...held.keys()]) cancelDelete(id);
}

/**
 * Run a save that takes the place of a deleted item. The save can keep the item's
 * id, so a delete after it would delete the new value: the save takes the delete
 * back. A save that fails leaves the delete as it was.
 */
export async function saveOverDelete<T>(
  id: string | undefined,
  save: () => Promise<T>,
): Promise<T> {
  const entry = id === undefined ? undefined : held.get(id);
  if (id === undefined || entry?.state !== "waiting") {
    await entry?.sent;
    return save();
  }
  entry.state = "saving";
  try {
    const saved = await save();
    if (held.get(id) === entry) cancelDelete(id);
    return saved;
  } catch (error) {
    entry.state = "waiting";
    if (entry.closed) entry.end();
    throw error;
  }
}

/**
 * Count down the undo time and move the bar with it, then end the message.
 *
 * The clock is a timer, as a hidden tab draws no frames and an animation stops in it.
 * The pointer or the focus on the message stops the clock only while the user can be
 * there: in a visible page of the window in use. After a sleep the time starts again,
 * and it runs only while the page is visible, so nothing goes without a message in view.
 *
 * Returns:
 *   Stops the clock.
 */
function startClock(entry: HeldDelete, message: () => HTMLElement | null): () => void {
  let left = UNDO_MS;
  let last = Date.now();
  let slept = false;
  const timer = setInterval(() => {
    const now = Date.now();
    const gap = Math.max(0, now - last);
    last = now;
    const el = message();
    const visible = document.visibilityState === "visible";
    if (gap > SLEEP_MS) {
      slept = true;
      left = UNDO_MS;
    } else if (entry.state !== "waiting") return;
    else if (visible && document.hasFocus() && el?.matches(":hover, :focus-within")) return;
    else if (visible || !slept) left -= gap;
    if (left <= 0) return entry.end();
    const bar = el?.querySelector<HTMLElement>("[role=progressbar]");
    if (bar) bar.style.transform = `scaleX(${left / UNDO_MS})`;
  }, TICK_MS);
  return () => clearInterval(timer);
}

function UndoMessage({
  id,
  root,
  message,
  keyboard,
  focusAfter,
}: {
  id: string;
  /** Takes the element of the whole message. */
  root: (el: HTMLElement) => void;
  message: string;
  keyboard: boolean;
  focusAfter: () => void;
}) {
  const button = React.useRef<HTMLButtonElement>(null);
  // After a key press the focus goes to Undo: a dialog around the list keeps Tab inside it.
  const [focused, setFocused] = React.useState(keyboard);
  const leave = () => {
    setFocused(false);
    focusAfter();
  };
  const body = (
    <span
      ref={(node) => {
        const el = node?.closest<HTMLElement>(".Toastify__toast");
        if (!el) return;
        // A press on the message must not close the dialog or panel around the list.
        el.setAttribute("data-modal-safe-portal", "");
        root(el);
      }}
      className="flex w-full items-center gap-3"
      onBlur={(event) => {
        if (event.currentTarget.contains(event.relatedTarget)) return;
        setFocused(false);
      }}
      onKeyDown={(event) => {
        // The held Enter that deleted the row must not press Undo too.
        if (event.repeat) event.preventDefault();
        else if (event.key === "Tab" && focused) {
          event.preventDefault();
          leave();
        }
      }}
    >
      <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{message}</span>
      <Button
        ref={button}
        type="button"
        variant="outline"
        size="sm"
        className="any-pointer-coarse:min-h-11"
        onClick={() => {
          // A press while the message closes is too late: the request is on its way.
          if (!/waiting|saving/.test(held.get(id)?.state ?? "")) return;
          // The row is back before the focus moves, so the focus can go to it.
          flushSync(() => cancelDelete(id));
          if (focused) leave();
        }}
      >
        {msg("shared_with_me.undo")}
      </Button>
    </span>
  );
  if (!focused) return body;
  return (
    // Pauses the focus trap of a dialog for the time that Undo has the focus.
    <FocusScope.FocusScope
      asChild
      onMountAutoFocus={(event) => {
        event.preventDefault();
        button.current?.focus();
      }}
      onUnmountAutoFocus={(event) => event.preventDefault()}
    >
      {body}
    </FocusScope.FocusScope>
  );
}

/**
 * Hide a row now and delete it when the undo time ends.
 *
 * Args:
 *   id: Names the row in `useHeldDeletes`. A new version of the item needs a new id.
 *   message: What goes, and what still works until the message closes.
 *   send: The request. The row stays away while it runs.
 *   failed: The error text. It names what stays, as the row can be out of view by then.
 *   event: The press on Delete.
 *   focusAfter: Moves the focus back from Undo to the list.
 *
 * Returns:
 *   False when the press does not count: the row is deleted already, or it is the second
 *   press of a double-click, which lands on the row that moved up.
 */
export function deleteWithUndo({
  id,
  message,
  send,
  failed,
  event,
  focusAfter,
}: {
  id: string;
  message: string;
  send: () => Promise<unknown>;
  failed: string;
  event: React.MouseEvent;
  focusAfter: () => void;
}): boolean {
  // A click from a key has no click count.
  const keyboard = event.detail === 0;
  const now = Date.now();
  const double = !keyboard && (event.detail > 1 || Math.abs(now - lastPress) < DOUBLE_CLICK_MS);
  if (double || held.has(id)) return false;
  lastPress = now;
  let el: HTMLElement | null = null;
  const run = async () => {
    try {
      await send();
      entry.state = "done";
    } catch {
      // Taken back meanwhile, so the row shows already and the error is not for this user.
      if (held.get(id) !== entry) return;
      held.delete(id);
      publish();
      toast.error(failed);
    }
  };
  const entry: HeldDelete = {
    state: "waiting",
    close: () => {
      stop();
      toast.dismiss(toastId);
    },
    end: () => {
      if (held.get(id) !== entry || entry.state !== "waiting") return;
      entry.state = "sending";
      entry.close();
      entry.sent = run();
    },
  };
  held.set(id, entry);
  const toastId = toast(
    () => (
      <UndoMessage
        id={id}
        root={(node) => (el = node)}
        message={message}
        keyboard={keyboard}
        focusAfter={focusAfter}
      />
    ),
    {
      autoClose: false,
      // A full bar (1) would make the toast close itself.
      progress: 0.999,
      closeOnClick: false,
      onClose: () => {
        entry.closed = true;
        entry.end();
      },
      className: UNDO_CLASS,
    },
  );
  const stop = startClock(entry, () => el);
  publish();
  return true;
}
