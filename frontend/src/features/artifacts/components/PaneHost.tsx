"use client";

import * as React from "react";
import { createPortal } from "react-dom";

import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { GitDiff, X } from "@/shared/ui/icons";

import { CHANGES_TAB, useArtifactPane, type PaneTab } from "../hooks/use-artifacts";
import { ArtifactPane } from "./ArtifactPane";

/**
 * The right pane's host: the Changes tab, then one tab for each open
 * artifact. With no artifact open it shows Changes alone, as before. At
 * phone width there is no tab row: an artifact opens full screen, with a
 * back control.
 */
export function PaneHost({
  changes,
  phone = false,
  onOpen,
  onSendError,
}: {
  /** The Changes pane. It stays mounted while an artifact shows. */
  changes: React.ReactNode;
  phone?: boolean;
  /** An artifact opened or the agent started one, so the host shows the pane. */
  onOpen?: () => void;
  onSendError?: (prompt: string) => void;
}) {
  const [state, dispatch] = useArtifactPane(onOpen);
  const selected: PaneTab | undefined = state.tabs.find((t) => t.key === state.selected);
  const select = (key: string) => dispatch({ type: "select", key });

  const pane = selected && (
    <ArtifactPane
      key={selected.key}
      tab={selected}
      onVersion={(version) => dispatch({ type: "version", key: selected.key, version })}
      onSendError={onSendError}
      onBack={phone ? () => select(CHANGES_TAB) : undefined}
    />
  );

  if (phone) {
    return (
      <>
        {changes}
        {pane &&
          createPortal(
            <div
              role="dialog"
              aria-modal="true"
              aria-label={selected.title || msg("artifacts.untitled")}
              className="fixed inset-0 z-50 bg-background"
            >
              {pane}
            </div>,
            document.body,
          )}
      </>
    );
  }

  const tabClass = (active: boolean) =>
    cn(
      "flex h-7 max-w-48 shrink-0 cursor-pointer items-center gap-1.5 rounded-md text-xs font-medium transition-colors",
      active ? "bg-muted text-foreground" : "text-muted-foreground hover:text-foreground",
    );
  return (
    <div className="flex h-full min-h-0 flex-col">
      {state.tabs.length > 0 && (
        <div
          role="tablist"
          aria-label={msg("artifacts.tabs")}
          className="flex h-10 shrink-0 items-center gap-1 overflow-x-auto border-b border-border/60 px-2"
        >
          <button
            type="button"
            role="tab"
            aria-selected={state.selected === CHANGES_TAB}
            className={cn(tabClass(state.selected === CHANGES_TAB), "px-2.5")}
            onClick={() => select(CHANGES_TAB)}
          >
            <GitDiff className="size-3.5" aria-hidden />
            {msg("submit.agentic_ide.changes_tab")}
          </button>
          {state.tabs.map((tab) => {
            const name = tab.title || msg("artifacts.untitled");
            const active = state.selected === tab.key;
            return (
              <div key={tab.key} className={cn(tabClass(active), "ps-2.5 pe-1")}>
                <button
                  type="button"
                  role="tab"
                  aria-selected={active}
                  className="min-w-0 truncate"
                  onClick={() => select(tab.key)}
                >
                  {name}
                </button>
                <button
                  type="button"
                  aria-label={formatMsg("artifacts.close_tab", { title: name })}
                  className="flex size-5 shrink-0 items-center justify-center rounded hover:bg-accent"
                  onClick={() => dispatch({ type: "close", key: tab.key })}
                >
                  <X className="size-3" aria-hidden />
                </button>
              </div>
            );
          })}
        </div>
      )}
      <div className={cn("min-h-0 flex-1", selected && "hidden")}>{changes}</div>
      {pane && <div className="min-h-0 flex-1">{pane}</div>}
    </div>
  );
}
