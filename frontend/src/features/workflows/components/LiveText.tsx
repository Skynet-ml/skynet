"use client";

import * as React from "react";

import { keepEngineWatch } from "@/features/local-engine";
import type { ChatUpdate } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { LoadingState } from "@/shared/ui/loading-state";
import { Bone } from "@/shared/ui/skeleton";
import { nextLiveText, type LiveText } from "../lib/live-text";
import { Markdown } from "./parts";

/** What the agent of a step says now, while it works. */
export function AgentSays({ chatId }: { chatId: string }) {
  const [said, setSaid] = React.useState<LiveText | null>(null);
  const [failed, setFailed] = React.useState<"gone" | "lost" | null>(null);
  React.useEffect(
    () =>
      keepEngineWatch<ChatUpdate>(
        "stream",
        "open",
        [chatId],
        (update) => {
          if (update.type === "error") {
            setFailed(update.error.code === "not_found" ? "gone" : "lost");
            return;
          }
          if (update.type === "connection" || update.type === "chat") return;
          setFailed(null);
          setSaid((last) => nextLiveText(last, update));
        },
        (error) => {
          if (error.code === "not_found") setFailed("gone");
          // The stream opens again by itself after a lost connection.
          else if (error.code !== "disconnected") setFailed("lost");
        },
      ),
    [chatId],
  );

  // The last words matter, so a long text shows its end.
  const box = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [said]);

  if (failed)
    return (
      <p className="ps-7.5 pb-2 text-xs text-muted-foreground">
        {msg(failed === "gone" ? "workflows.chat_gone" : "workflows.live_failed")}
      </p>
    );
  if (!said)
    return (
      <div className="ps-7.5 pb-2">
        <LoadingState name="workflow-agent-text" skeleton={<Bone className="h-4 w-48" />} />
      </div>
    );
  if (!said.text) return null;
  return (
    <div
      ref={box}
      role="group"
      tabIndex={0}
      aria-label={msg("workflows.agent_says")}
      className="ms-7.5 mb-2 max-h-48 overflow-y-auto border-s-2 border-border ps-3 focus-visible:outline-2 focus-visible:outline-ring"
    >
      <Markdown>{said.text}</Markdown>
    </div>
  );
}
