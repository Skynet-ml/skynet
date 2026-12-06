"use client";

import { redirect } from "next/navigation";
import { AgentChatPage, isGeneralistAgentEnabled } from "@/features/agent-panel";
import { AgenticIde } from "@/features/submit/agentic-ide/AgenticIde";

// /chat has no run draft yet: the Changes tab stays empty, and the other tabs work.
const NO_TEXTS: Readonly<Record<string, string>> = {};
const noWrite = () => undefined;

export default function ChatPage() {
  // With the flag off no panel portals into the dock, so /chat would be empty.
  if (!isGeneralistAgentEnabled()) redirect("/");
  return (
    <AgentChatPage
      layout={(chat) => (
        <AgenticIde
          chat={chat}
          texts={NO_TEXTS}
          repo={null}
          busy={false}
          onWrite={noWrite}
          defaultPaneOpen
        />
      )}
    />
  );
}
