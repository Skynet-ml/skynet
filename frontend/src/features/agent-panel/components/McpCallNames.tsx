"use client";

import { msg } from "@/shared/lib/messages";

import { exactLeaf } from "../lib/exact-value";
import type { PendingApprovalPayload } from "../lib/types";

// The details list a longer name in full.
const NAME_MAX = 200;

/** The server and the tool that a call of a repository's MCP server is for, so nobody approves an unseen name. */
export function McpCallNames({ payload }: { payload: PendingApprovalPayload }) {
  if (payload.tool !== "repository_mcp_call") return null;
  const rows = [
    [msg("agent.approval.mcp_server"), payload.arguments?.server],
    [msg("agent.approval.mcp_tool"), payload.arguments?.tool],
  ] as const;
  return (
    <div
      className="mb-1.5 flex flex-col gap-0.5 px-2 pt-1 text-[0.75rem]"
      data-testid="approval-mcp-call"
    >
      {rows.map(([label, value]) => {
        const name = Array.from(exactLeaf(value));
        return (
          <span key={label} className="text-muted-foreground">
            {label}:{" "}
            <bdi dir="ltr" className="break-all font-mono text-foreground">
              {name.length > NAME_MAX ? `${name.slice(0, NAME_MAX).join("")}…` : name.join("")}
            </bdi>
          </span>
        );
      })}
    </div>
  );
}
