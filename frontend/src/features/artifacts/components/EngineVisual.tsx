"use client";

import * as React from "react";

import { EngineError, engineCall } from "@/features/local-engine";
import type { ChatVisual } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import { ChartSkeleton } from "@/shared/ui/rows-skeleton";
import type { PageSelectionActions } from "./PageSelection";
import { VisualApp, type AppRight } from "./VisualApp";
import { VisualPage } from "./VisualPage";

const LOADING_HEIGHT = 240;
const START_WAIT_MS = 1000;

type State = ChatVisual | "loading" | "failed" | "off";

/** What a call of a chat of the local engine draws: a page, or the app of an MCP server. */
export function EngineVisual({
  chatId,
  itemId,
  ...selection
}: PageSelectionActions & { chatId: string; itemId: string }) {
  const [state, setState] = React.useState<State>("loading");
  const [run, setRun] = React.useState(0);
  // For this view of this app only: the next time that the chat opens, the app has none of them.
  const view = `${chatId} ${itemId}`;
  const [rights, setRights] = React.useState<{ view: string; allowed: readonly AppRight[] }>({ view, allowed: [] });
  const allowed = rights.view === view ? rights.allowed : [];
  const allowLocal = allowed.includes("local");
  React.useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = () =>
      engineCall<ChatVisual>(
        "visuals",
        "open",
        chatId,
        itemId,
        ...(allowLocal ? [true] : []),
      ).then(
        (visual) => {
          if (live) setState(visual);
        },
        (error: unknown) => {
          if (!live) return;
          const reason = error instanceof EngineError ? error.reason : undefined;
          if (reason === "starting") timer = setTimeout(() => void load(), START_WAIT_MS);
          else setState(reason === "off" ? "off" : "failed");
        },
      );
    setState("loading");
    void load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [chatId, itemId, run, allowLocal]);
  // An app's page works only once, so a new view of the app needs a new page from the engine.
  const reload = React.useCallback(() => setRun((count) => count + 1), []);

  if (state === "off") return null;
  if (state === "loading")
    return (
      <LoadingState
        name="engine-visual"
        srLabel={msg("shared.agent.visualization_loading")}
        skeleton={<ChartSkeleton height={LOADING_HEIGHT} />}
      />
    );
  if (state === "failed")
    return (
      <InlineErrorRow
        message={msg("visuals.load_failed")}
        action={
          <Button variant="outline" size="xs" onClick={reload}>
            {msg("artifacts.retry")}
          </Button>
        }
      />
    );
  return (
    // Settings can make a preview wider than the messages; it stays centered on them, inside the chat.
    <div data-find-entry={itemId} className="relative start-1/2 w-[max(100%,min(var(--preview-width,0px),100cqw-2.5rem))] -translate-x-1/2 rtl:translate-x-1/2">
      {state.kind === "html" ? (
        <VisualPage page={state} {...selection} />
      ) : (
        <VisualApp
          key={state.proof}
          app={state}
          chatId={chatId}
          itemId={itemId}
          allowed={allowed}
          onAllow={(right, on) => {
            setRights({ view, allowed: [...allowed.filter((one) => one !== right), ...(on ? [right] : [])] });
            reload();
          }}
          onReload={reload}
        />
      )}
    </div>
  );
}
