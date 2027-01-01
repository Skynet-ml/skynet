"use client";

import * as React from "react";

import { MessageMarkdown, RawText } from "@/shared/ui/agent/lazy-message-markdown";
import type { AgentToolCall } from "@/shared/ui/agent/types";

import { ToolCallRow } from "./ToolCallRow";

/** The message that the agent shows the user with send_to_user: open Markdown, as the reply's own text. */
export function SendToUserCard({ call }: { call: AgentToolCall }) {
  if (call.status === "error" || call.userDeclined) return <ToolCallRow call={call} />;
  const args = ((call.payload ?? {}) as { arguments?: { message?: unknown } | null }).arguments;
  const content = typeof args?.message === "string" ? args.message.trim() : "";
  if (!content) return null;
  return (
    <div className="text-(length:--chat-font-size,0.875rem) leading-relaxed text-foreground">
      <React.Suspense fallback={<RawText text={content} />}>
        <MessageMarkdown content={content} />
      </React.Suspense>
    </div>
  );
}
