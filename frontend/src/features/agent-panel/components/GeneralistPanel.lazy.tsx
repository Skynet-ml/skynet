"use client";

import dynamic from "next/dynamic";
import { createPortal } from "react-dom";

import { useWait, WAIT_DELAY_MS } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { rememberWait } from "@/shared/lib/wait-estimate";
import { LoadingState } from "@/shared/ui/loading-state";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { useGeneralistPanelStateOptional } from "../hooks/use-panel-state";

const CODE_WAIT = "chat-panel-code";

/** Load the chat's code, and remember a long load: its loader leaves the page before it can. */
export async function loadPanel<T>(load: () => Promise<T>): Promise<T> {
  const began = performance.now();
  const code = await load();
  const took = performance.now() - began;
  if (took >= WAIT_DELAY_MS) rememberWait(CODE_WAIT, took);
  return code;
}

/** The dock while the chat's code loads: a new chat or a saved one, so no shape is known. */
export function PanelLoading() {
  const dock = useGeneralistPanelStateOptional()?.panelDock ?? null;
  const wait = useWait({ key: CODE_WAIT, active: true });
  if (!dock) return null;
  return createPortal(
    <div className="m-auto flex flex-col items-center gap-4">
      <LoadingState srLabel={msg("shared.agent.ui_loading")} className="py-0" />
      <WaitProgress wait={wait} label={msg("shared.agent.ui_loading")} />
    </div>,
    dock,
  );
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
