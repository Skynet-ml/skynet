"use client";

import type { ChatMessage } from "@/features/local-engine/types";
import { AgentThread } from "@/shared/ui/agent/agent-thread";
import { ChatTranscript } from "@/shared/ui/agent/chat-transcript";
import * as React from "react";

import { useToolNames } from "./hooks/use-tool-names";
import { toMessages } from "./lib/conversation-api";
import { engineRows } from "./lib/engine-history";

const never = () => false;

/** The messages of an engine chat to read only, such as one that runs on another computer. */
export default function EngineThread({
  messages,
  header,
}: {
  messages: readonly ChatMessage[];
  /** Above the first message. */
  header?: React.ReactNode;
}) {
  const shown = React.useMemo(
    // No active turn: the text that the agent writes now shows too.
    () => toMessages(engineRows({ messages, activeTurnId: null, chat: { interactionMode: "default" } })),
    [messages],
  );
  const toolNames = useToolNames(shown);
  return (
    <AgentThread scrollDeps={[shown.length, shown.at(-1)?.content]}>
      {header}
      <ChatTranscript
        toolNames={toolNames}
        messages={shown}
        streaming={false}
        editAndResend={never}
        editable={false}
      />
    </AgentThread>
  );
}
