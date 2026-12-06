"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { Books } from "@/shared/ui/icons";

import { LibraryList } from "../components/LibraryList";
import { ShareNotice } from "../components/ShareNotice";
import type { TabProps, TabView } from "./registry";

/** The Library tab: the user's UI library and received shares, with a dot for a new share (SKY-1057). */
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
  Body: ({ ctx }: TabProps) => (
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
  ),
};
