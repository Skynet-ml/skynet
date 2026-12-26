"use client";

import * as React from "react";
import { flushSync } from "react-dom";
import { FocusScope } from "radix-ui/internal";
import { toast, type Id } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";

/**
 * Delete with Undo: the row goes at once, and the request goes out only when the
 * message closes. The page holds the delete in memory, so a page that closes or
 * reloads first deletes nothing, and the row shows again on the next load.
 */

// As long as the other toast in the app that asks for a decision. Also in UNDO_CLASS.
const UNDO_MS = 8000;

const UNDO_CLASS = cn(
  // An open dialog turns off the pointer for the page behind it.
  "pointer-events-auto text-sm !py-3 !px-4 data-[in=false]:pointer-events-none",
  // The bar is the clock. The keyboard focus stops it, as the pointer does.
  "[&:focus-within_[role=progressbar]]:[animation-play-state:paused]!",
  // The Reduce motion setting cuts every animation to 0.01ms, and that would end the undo time at once.
  "[&_[role=progressbar]]:[animation-duration:8000ms]!",
);

interface HeldDelete {
  state: "waiting" | "sending" | "done";
  /** Close the message. */
  close: () => void;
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
 * Clear the way for a save that takes the place of a deleted item. The save can
 * keep the item's id, so a delete after it would delete the new value.
 */
export async function settleDelete(id: string): Promise<void> {
  const entry = held.get(id);
  if (entry?.state === "waiting") cancelDelete(id);
  else await entry?.sent;
}

function UndoMessage({
  id,
  toastId,
  message,
  keyboard,
  focusAfter,
}: {
  id: string;
  toastId: Id;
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
        // A press on the message must not close the dialog or panel around the list.
        node?.closest(".Toastify__toast")?.setAttribute("data-modal-safe-portal", "");
      }}
      className="flex w-full items-center gap-3"
      onBlur={(event) => {
        if (event.currentTarget.contains(event.relatedTarget)) return;
        setFocused(false);
        // Alt+T, the shortcut of the toasts, stops the clock and does not start it again.
        if (!event.currentTarget.closest(".Toastify__toast:hover")) toast.play({ id: toastId });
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
          if (held.get(id)?.state !== "waiting") return;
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
}): void {
  if (held.has(id)) return;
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
  // A click from a key has no click count.
  const keyboard = event.detail === 0;
  const entry: HeldDelete = { state: "waiting", close: () => toast.dismiss(toastId) };
  held.set(id, entry);
  const toastId = toast(
    ({ toastProps }) => (
      <UndoMessage
        id={id}
        toastId={toastProps.toastId}
        message={message}
        keyboard={keyboard}
        focusAfter={focusAfter}
      />
    ),
    {
      autoClose: UNDO_MS,
      closeOnClick: false,
      onClose: () => {
        if (held.get(id) !== entry || entry.state !== "waiting") return;
        entry.state = "sending";
        entry.sent = run();
      },
      className: UNDO_CLASS,
    },
  );
  publish();
}
