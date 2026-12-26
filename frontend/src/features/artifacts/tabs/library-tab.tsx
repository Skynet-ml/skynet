"use client";

import * as React from "react";

import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Books } from "@/shared/ui/icons";
import { useListEntrance } from "@/shared/ui/list-motion";

import { LibraryList } from "../components/LibraryList";
import { ShareNotice } from "../components/ShareNotice";
import { EmptyState, TabLoadError, TabLoading } from "./empty-state";
import type { TabProps, TabRequest, TabView } from "./registry";

const LIBRARY_PARAM = "library";
const LIBRARY_LAYOUT_KEY = "artifacts-tab:library";

/** The chat with its Library tab open: where a claimed artifact share link lands. */
export function libraryHref(): string {
  return `/chat?${LIBRARY_PARAM}`;
}

/**
 * Open the Library tab that a `/chat?library` link asks for, once, and take the
 * parameter out of the URL so a reload does not open it again.
 *
 * Args:
 *   open: Opens the tab in this pane.
 */
export function useLibraryLink(open: (request: TabRequest) => void): void {
  React.useEffect(() => {
    const url = new URL(window.location.href);
    if (!url.searchParams.has(LIBRARY_PARAM)) return;
    url.searchParams.delete(LIBRARY_PARAM);
    window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
    open({ kind: "library", ref: null, preview: false });
  }, [open]);
}

/**
 * The Library tab: the user's UI library and received shares, with a dot for a
 * new share (SKY-1057), and one line when all are empty.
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
  Body: function LibraryBody({ ctx }: TabProps) {
    const { entries, artifacts, shares, loaded, error, reload } = ctx.library;
    const none = entries.length === 0 && artifacts.length === 0 && shares.length === 0;
    const rows = useSkeletonRows(LIBRARY_LAYOUT_KEY, 46, 3);
    useRememberedCount(LIBRARY_LAYOUT_KEY, loaded ? entries.length + artifacts.length : null);
    const list = React.useRef<HTMLDivElement>(null);
    useListEntrance(list, none && !loaded, "li");
    // Empty lists before every read succeeds are unknown, not empty.
    if (none && !loaded) {
      return error ? (
        <TabLoadError text={msg("artifacts.library.load_failed")} onRetry={reload} />
      ) : (
        <TabLoading rows={rows} variant="titles" />
      );
    }
    if (none) {
      return (
        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
          <EmptyState
            icon={Books}
            text={formatMsg("artifacts.tab_empty", { tab: msg("artifacts.library.tab") })}
          />
        </div>
      );
    }
    return (
      <div ref={list} className="flex min-h-0 flex-1 flex-col">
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
