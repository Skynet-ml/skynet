"use client";

import { redirect } from "next/navigation";
import { AgentChatPage, isGeneralistAgentEnabled } from "@/features/agent-panel";

export default function ChatPage() {
  // With the flag off no panel portals into the dock, so /chat would be empty.
  if (!isGeneralistAgentEnabled()) redirect("/");
  return <AgentChatPage />;
}
