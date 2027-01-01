"use client";

import * as React from "react";

import { behaviourBridge, readBehaviour } from "../bridge";

/** The programs that a close would stop, and the close itself. They stay while the dialog fades out. */
interface TerminalQuestion {
  open: boolean;
  command: string;
  close: () => void;
}

/**
 * Ask before a close that stops a running program, in the installed app only.
 *
 * Returns:
 *   The open question, `drop` to forget it, and `closing`, which each close goes through
 *   with a function that starts one check per terminal: the program's name, or null when none runs.
 */
export function useTerminalClose() {
  const [question, setQuestion] = React.useState<TerminalQuestion>({
    open: false,
    command: "",
    close: () => {},
  });
  const reading = React.useRef(false);
  const closing = React.useCallback(
    (check: () => ReadonlyArray<Promise<string | null>>, close: () => void) => {
      if (!behaviourBridge()) return close();
      // A second click while the first one still waits would close twice.
      if (reading.current) return;
      const checks = check();
      if (checks.length === 0) return close();
      reading.current = true;
      // A program that cannot be read must not keep the tab open.
      const names = Promise.all(checks.map((each) => each.catch(() => null)));
      const wanted = readBehaviour().then(
        (saved) => saved.askBeforeTerminalClose,
        () => true,
      );
      void Promise.all([names, wanted]).then(([found, asks]) => {
        reading.current = false;
        const running = found.filter((name) => name !== null);
        if (asks && running.length > 0)
          setQuestion({ open: true, command: running.join("\n"), close });
        else close();
      });
    },
    [],
  );
  const drop = React.useCallback(() => setQuestion((shown) => ({ ...shown, open: false })), []);
  return { question, drop, closing };
}
