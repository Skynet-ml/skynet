"use client";

import dynamic from "next/dynamic";
import { createPortal } from "react-dom";

import { useWait } from "@/shared/hooks/use-wait";
import { rememberWait } from "@/shared/lib/wait-estimate";

import { useGeneralistPanelStateOptional } from "../hooks/use-panel-state";
import { ChatPaneSkeleton } from "./ChatThreadSkeleton";

const CODE_WAIT = "chat-panel-code";
// The code can load before a page shows the chat.
let codeBegan: number | null = null;

/** Load the chat's code, and remember its time: the loader leaves the page before it can. */
export async function loadPanel<T>(load: () => Promise<T>): Promise<T> {
  codeBegan = Date.now();
  const began = performance.now();
  const code = await load();
  const took = performance.now() - began;
  rememberWait(CODE_WAIT, took);
  return code;
}

/** The dock while the chat's code loads: the same skeleton as a chat that loads. */
export function PanelLoading() {
  const dock = useGeneralistPanelStateOptional()?.panelDock ?? null;
  // Without a dock nobody sees the load, and `loadPanel` remembers its time.
  const wait = useWait({
    key: CODE_WAIT,
    active: dock !== null,
    startedAt: codeBegan,
    failed: dock === null,
    skeletonFirst: true,
  });
  if (!dock) return null;
  return createPortal(<ChatPaneSkeleton wait={wait} />, dock);
}

// The full agent-chat tree (conversation store, transcript, react-markdown via
// agent-bubble) never renders on first paint, yet the always-mounted AppShell
// pulls it into the shared first-load chunk through the feature barrel. Re-export
// a lazily-loaded GeneralistPanel so the body code-splits out of the barrel's
// static graph; it keeps the chat streams alive and portals into a dock, so it
// stays mounted and its chunk fetches post-hydration, off the first-paint critical path. Kept in a dedicated
// "use client" module because `ssr: false` is only valid in Client Components.
export const GeneralistPanel = dynamic(
  () => loadPanel(() => import("./GeneralistPanel")).then((m) => m.GeneralistPanel),
  { ssr: false, loading: PanelLoading },
);
