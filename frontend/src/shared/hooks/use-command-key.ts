import * as React from "react";

import { commandOf, type KeyCommand } from "@/shared/lib/key-rules";

const TEXT_FIELD = 'input, textarea, select, [contenteditable="true"]';
const DIALOG = '[role$="dialog"][data-state="open"]';

/**
 * Runs a command that has no fixed key: only the user's rules give it one. The key waits while a
 * dialog is open.
 *
 * Args:
 *   command: The command.
 *   run: What it does. False: it cannot now, and the key stays free.
 *   enabled: False where the command has no meaning.
 *   inDialog: The command belongs to a screen inside a dialog. It works there, but a second dialog
 *     and a text field keep their keys.
 */
export function useCommandKey(
  command: KeyCommand,
  run: () => boolean | void,
  enabled = true,
  inDialog = false,
): void {
  const press = React.useEffectEvent((event: KeyboardEvent) => {
    if (event.defaultPrevented || event.isComposing || commandOf(event) !== command) return;
    if (document.querySelectorAll(DIALOG).length > (inDialog ? 1 : 0)) return;
    if (inDialog && event.target instanceof Element && event.target.closest(TEXT_FIELD)) return;
    if (!event.repeat && run() === false) return;
    event.preventDefault();
    event.stopPropagation();
  });
  React.useEffect(() => {
    if (!enabled) return;
    const listener = (event: KeyboardEvent) => press(event);
    // Capture: the editor and the terminal have their own use for some of these keys.
    window.addEventListener("keydown", listener, true);
    return () => window.removeEventListener("keydown", listener, true);
  }, [enabled]);
}

/**
 * `useCommandKey` as an element. A command that changes the refs and the state of a large component
 * goes here: React Compiler does not let such a function go to a hook.
 */
export function CommandKey({ command, run }: { command: KeyCommand; run: () => boolean | void }): null {
  useCommandKey(command, run);
  return null;
}
