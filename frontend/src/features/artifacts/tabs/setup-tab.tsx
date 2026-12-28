"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { SlidersHorizontal } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";

import { EmptyState } from "./empty-state";
import type { TabProps, TabView } from "./registry";

/**
 * The chat setup above the pane: whether the user or the agent started it.
 * Null outside a chat, for example in the pane of the /submit wizard.
 */
export const ChatSetupContext = React.createContext<{ started: boolean; start: () => void } | null>(
  null,
);

// Loaded on first use: the wizard is large, and the submit feature imports the artifacts feature back.
const ChatSetup = React.lazy(() =>
  import("@/features/submit/components/v2/UnifiedWizard").then((m) => ({ default: m.ChatSetup })),
);

function SetupBody({ ctx }: TabProps) {
  // Outside a chat no wizard loads, so the /submit wizard never nests one.
  if (!React.useContext(ChatSetupContext))
    return <EmptyState icon={SlidersHorizontal} text={msg("submit.setup_tab.empty")} />;
  return (
    <React.Suspense
      fallback={<LoadingState srLabel={msg("artifacts.loading")} className="flex-1" />}
    >
      <ChatSetup launches={ctx.setupLaunch} onLaunched={ctx.takeSetupLaunch} />
    </React.Suspense>
  );
}

/**
 * A Setup tab: the wizard of the chat's draft, which all Setup tabs of the chat share.
 * Only the selected tab's body mounts, so the pane holds the agent's queued
 * launch in `ctx.setupLaunch`. The body starts the run when the count is above
 * 0, on mount or on a change, and then calls `ctx.takeSetupLaunch`.
 */
export const setupTab: TabView = {
  name: () => msg("artifacts.setup_tab"),
  Label: () => (
    <>
      <SlidersHorizontal className="size-3.5 shrink-0" aria-hidden />
      <span className="min-w-0 truncate">{msg("artifacts.setup_tab")}</span>
    </>
  ),
  Body: SetupBody,
};
