import * as React from "react";

import { isMac } from "@/shared/hooks/use-is-mac";
import { commandOf, type KeyCommand } from "@/shared/lib/key-rules";

/** What the Terminal tab in front does with a key. False: the pane does it. `alone`: no other Terminal tab is open. */
type FrontTerminal = (command: KeyCommand, alone: boolean) => boolean;

let front: FrontTerminal | null = null;

/** Give the pane's keys to the Terminal tab on show. */
export function useFrontTerminal(active: boolean, run: FrontTerminal): void {
  const latest = React.useEffectEvent(run);
  React.useEffect(() => {
    if (!active) return;
    const mine: FrontTerminal = (command, alone) => latest(command, alone);
    front = mine;
    return () => {
      if (front === mine) front = null;
    };
  }, [active]);
}

export interface TerminalKeyActions {
  /** Another Terminal tab than the one in front is open. */
  others: boolean;
  toggle: () => void;
  open: () => void;
  /** Close the Terminal tab in front. */
  close: () => void;
  step: (by: 1 | -1) => void;
}

const DIALOG = '[role$="dialog"][data-state="open"]';

/**
 * The terminal's keys, from the user's rules. Only a key press opens the terminal here.
 *
 * Args:
 *   enabled: The pane can have a Terminal tab.
 *   root: The pane.
 *   actions: What the pane does.
 */
export function useTerminalKeys(
  enabled: boolean,
  root: React.RefObject<HTMLElement | null>,
  actions: TerminalKeyActions,
): void {
  const held = React.useRef<string | null>(null);
  const press = React.useEffectEvent((event: KeyboardEvent) => {
    // The first press can close the last terminal. The repeats of a held Cmd+W must not go on to
    // the pane, which closes the next tab.
    if (!event.repeat) held.current = null;
    else if (held.current === event.code) {
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    if (event.defaultPrevented || event.isComposing) return;
    const command = commandOf(event);
    if (!command?.startsWith("terminal.")) return;
    if (root.current?.closest("[hidden]") || document.querySelector(DIALOG)) return;
    const shown = front !== null && !root.current?.closest("[inert]");
    // The keys that need a terminal in front stay free for the rest of the app without one.
    if (!shown && command !== "terminal.toggle" && command !== "terminal.new") return;
    event.preventDefault();
    event.stopPropagation();
    held.current = event.code;
    if (event.repeat) return;
    if (command === "terminal.toggle") {
      actions.toggle();
      // The pane takes the focus only after it is on show again.
      requestAnimationFrame(() => front?.(command, false));
      return;
    }
    if (command === "terminal.new") return actions.open();
    if (front?.(command, !actions.others)) return;
    if (command === "terminal.close") return actions.close();
    if (command === "terminal.next") return actions.step(1);
    if (command === "terminal.previous") return actions.step(-1);
  });
  React.useEffect(() => {
    if (!enabled) return;
    const listener = (event: KeyboardEvent) => press(event);
    // Capture: the terminal would send the key to the shell.
    window.addEventListener("keydown", listener, true);
    return () => window.removeEventListener("keydown", listener, true);
  }, [enabled]);
}

/**
 * Cmd+K clears the focused terminal on a Mac. Elsewhere it opens the search.
 *
 * Args:
 *   host: The element around the terminal.
 *   running: The shell runs.
 *   clear: Clears the terminal.
 */
export function useClearKey(
  host: React.RefObject<HTMLElement | null>,
  running: boolean,
  clear: () => void,
): void {
  const press = React.useEffectEvent((event: KeyboardEvent) => {
    if (!event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    if (event.code !== "KeyK" || !host.current?.contains(document.activeElement)) return;
    event.preventDefault();
    event.stopPropagation();
    if (!event.repeat) clear();
  });
  React.useEffect(() => {
    if (!running || !isMac()) return;
    const listener = (event: KeyboardEvent) => press(event);
    // Capture: the search has the same key.
    window.addEventListener("keydown", listener, true);
    return () => window.removeEventListener("keydown", listener, true);
  }, [running]);
}
