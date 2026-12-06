"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { Books } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import { LibraryList } from "../components/LibraryList";
import { ShareNotice } from "../components/ShareNotice";
import type { TabProps, TabView } from "./registry";
import { askAgent } from "./tasks-tab";

/**
 * Show the empty library line and its ask action.
 *
 * Args:
 *   ask: The ask action, or undefined when the pane cannot reach the agent.
 */
function LibraryEmpty({ ask }: { ask?: () => void }) {
  // The ask action sends a paid agent turn, so one empty state sends it once.
  const [used, setUsed] = React.useState(false);
  return (
    <div data-empty className="flex flex-col items-start gap-2 p-4">
      <p className="text-sm text-muted-foreground">{msg("artifacts.library.empty_all.text")}</p>
      {ask && (
        <Button
          variant="outline"
          size="xs"
          disabled={used}
          onClick={() => {
            setUsed(true);
            ask();
          }}
        >
          {msg("artifacts.library.empty_all.ask")}
        </Button>
      )}
    </div>
  );
}

/**
 * The Library tab: the user's UI library and received shares, with a dot for a
 * new share (SKY-1057), and one line with one action when all are empty (SKY-1154).
 */
export const libraryTab: TabView = {
  name: () => msg("artifacts.library.tab"),
  Label: ({ ctx, active }: TabProps) => (
    <>
      <Books className="size-3.5" aria-hidden />
      {msg("artifacts.library.tab")}
      {ctx.library.shares.length > 0 && !active && (
        <span data-share-dot className="size-1.5 rounded-full bg-primary">
          <span className="sr-only">{msg("artifacts.library.new_share")}</span>
        </span>
      )}
    </>
  ),
  Body: ({ ctx }: TabProps) => {
    const { entries, artifacts, shares, loaded, error, reload } = ctx.library;
    const none = entries.length === 0 && artifacts.length === 0 && shares.length === 0;
    // Empty lists before every read succeeds are unknown, not empty, so they get no ask action.
    if (none && !loaded) {
      return error ? (
        <div data-load-error className="flex flex-col items-start gap-2 p-4">
          <p role="alert" className="text-sm text-muted-foreground">
            {msg("artifacts.library.load_failed")}
          </p>
          <Button variant="outline" size="xs" onClick={reload}>
            {msg("artifacts.retry")}
          </Button>
        </div>
      ) : (
        <p data-loading role="status" className="p-4 text-sm text-muted-foreground">
          {msg("artifacts.loading")}
        </p>
      );
    }
    if (none)
      return (
        <LibraryEmpty ask={askAgent(ctx, () => msg("artifacts.library.empty_all.ask_prompt"))} />
      );
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <LibraryList
          entries={ctx.library.entries}
          artifacts={ctx.library.artifacts}
          conversationId={ctx.conversationId}
          notices={ctx.library.shares.map((share) => (
            <ShareNotice key={share.id} share={share} />
          ))}
        />
      </div>
    );
  },
};
