"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { FolderLevel } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ArrowUp, Folder } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";

const ROW_CLASS = "flex w-full min-w-0 items-center gap-2.5 px-2.5 py-2";
const ROW_BUTTON_CLASS = `${ROW_CLASS} cursor-pointer text-start text-sm hover:bg-accent/50 focus-visible:bg-accent/50 focus-visible:outline-none disabled:cursor-default disabled:opacity-60`;

/**
 * The folders of a linked computer, or of this one in a paired browser: no folder window can look there.
 *
 * Args:
 *   environmentId: The linked computer, or null for the computer of this page, whose list is open from the
 *     start. Give the component a new key for another one.
 *   disabled: Take no clicks.
 *   pickLabel: The text of the button that takes the folder.
 *   onPick: Called with the folder that the user chose.
 */
export function FolderBrowser({
  environmentId,
  disabled,
  pickLabel = msg("agent.project_copy.browse.use"),
  onPick,
}: {
  environmentId: string | null;
  disabled: boolean;
  pickLabel?: string;
  onPick: (folder: string) => void;
}) {
  const own = environmentId === null;
  const [open, setOpen] = React.useState(own);
  // An empty path is the home folder there.
  const [path, setPath] = React.useState("");
  const [attempt, setAttempt] = React.useState(0);
  const [shown, setShown] = React.useState<FolderLevel | null>(null);
  const [failed, setFailed] = React.useState(false);

  React.useEffect(() => {
    if (!open) return;
    let gone = false;
    setShown(null);
    setFailed(false);
    (own
      ? engineCall<FolderLevel>("files", "browse", path)
      : engineCall<FolderLevel>("projectCopies", "browse", { environmentId, path })
    ).then(
      (answer) => {
        if (!gone) setShown(answer);
      },
      () => {
        if (!gone) setFailed(true);
      },
    );
    return () => {
      gone = true;
    };
  }, [open, own, environmentId, path, attempt]);

  const go = (next: string) => {
    // The old rows must not take a second click for the new folder.
    setShown(null);
    setPath(next);
  };

  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      {!own && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="self-start"
          disabled={disabled}
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open ? msg("agent.project_copy.browse.close") : msg("agent.project_copy.browse")}
        </Button>
      )}
      {open && (
        <div className="min-w-0 border border-border/60">
          {failed ? (
            <InlineErrorRow
              message={msg("agent.project_copy.browse.failed")}
              action={
                <>
                  {path && (
                    <Button type="button" variant="ghost" size="sm" onClick={() => go("")}>
                      {msg("agent.project_copy.browse.home")}
                    </Button>
                  )}
                  <Button type="button" variant="ghost" size="sm" onClick={() => setAttempt((count) => count + 1)}>
                    {msg("connectors.retry")}
                  </Button>
                </>
              }
            />
          ) : !shown ? (
            <RowsSkeleton rows={4} label={msg("agent.project_copy.browse.loading")} rowClassName={ROW_CLASS} icon={16} />
          ) : (
            <>
              <div className="flex min-w-0 items-center gap-2 border-b border-border/60 px-2.5 py-2">
                <bdi dir="ltr" className="min-w-0 flex-1 truncate text-xs text-muted-foreground" title={shown.path}>
                  {shown.path}
                </bdi>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  disabled={disabled}
                  onClick={() => {
                    onPick(shown.path);
                    if (!own) setOpen(false);
                  }}
                >
                  {pickLabel}
                </Button>
              </div>
              <ul className="max-h-48 overflow-y-auto">
                {shown.parent !== null && (
                  <li>
                    <button
                      type="button"
                      className={ROW_BUTTON_CLASS}
                      disabled={disabled}
                      onClick={() => go(shown.parent!)}
                    >
                      <ArrowUp className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                      {msg("agent.project_copy.browse.up")}
                    </button>
                  </li>
                )}
                {shown.folders.map((folder) => (
                  <li key={folder.path}>
                    <button
                      type="button"
                      className={ROW_BUTTON_CLASS}
                      disabled={disabled}
                      onClick={() => go(folder.path)}
                    >
                      <Folder className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                      <bdi dir="auto" className="truncate">
                        {folder.name}
                      </bdi>
                    </button>
                  </li>
                ))}
              </ul>
              {shown.folders.length === 0 && (
                <p className="px-2.5 py-2 text-xs text-muted-foreground">{msg("agent.project_copy.browse.empty")}</p>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
