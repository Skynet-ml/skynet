"use client";

import { AnimatePresence, motion, useReducedMotion } from "motion/react";

import { screenText } from "@/shared/lib/screen-texts";
import type { QuitShortcut } from "../types";

const text = screenText("desktop_behaviour");

/** The app's question after the quit shortcut: hold it, or press it again. It goes away by itself. */
export function QuitNotice({
  open,
  mode,
  shortcut,
}: {
  open: boolean;
  mode: Exclude<QuitShortcut, "direct">;
  /** As the computer writes it, such as ⌘Q. */
  shortcut: string;
}) {
  const still = useReducedMotion();
  return (
    <div
      role="status"
      className="pointer-events-none fixed inset-x-4 bottom-10 z-50 flex justify-center"
    >
      <AnimatePresence>
        {open && (
          <motion.p
            className="bg-foreground px-4 py-2.5 text-center text-sm font-medium text-background"
            initial={{ opacity: 0, y: still ? 0 : 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.18 }}
          >
            {text(`notice_${mode}`, { shortcut: `\u2068${shortcut}\u2069` })}
          </motion.p>
        )}
      </AnimatePresence>
    </div>
  );
}
