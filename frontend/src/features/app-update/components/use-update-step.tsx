"use client";

import { useState, type ReactNode } from "react";

import type { OpenChat, UpdateActions, UpdateState } from "../types";
import { RestartDialog } from "./RestartDialog";

/** The next step of an update, the same in the sidebar and in the settings. A restart asks first. */
export function useUpdateStep({
  state,
  chats,
  notes,
  actions,
}: {
  state: UpdateState;
  chats: OpenChat[] | null;
  notes: string[];
  actions: UpdateActions;
}): { run: (() => void) | null; dialog: ReactNode } {
  const [asks, setAsks] = useState(false);
  const ask = () => setAsks(true);
  const failedStep = { check: actions.check, download: actions.download, install: ask };
  const run =
    state.kind === "available"
      ? actions.download
      : state.kind === "ready"
        ? ask
        : state.kind === "failed"
          ? failedStep[state.step]
          : null;
  return {
    run,
    dialog: "version" in state && state.version && (
      <RestartDialog
        open={asks}
        onOpenChange={setAsks}
        version={state.version}
        chats={chats}
        notes={notes}
        onRestart={() => {
          setAsks(false);
          actions.restart();
        }}
      />
    ),
  };
}
