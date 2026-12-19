"use client";

import * as React from "react";
import { toast } from "react-toastify";
import {
  listMcpTools,
  mcpConnectionSource,
  updateMcpConnection,
  type McpConnection,
  type McpTool,
  type McpToolApproval,
} from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { LoadingState } from "@/shared/ui/loading-state";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Segmented } from "@/shared/ui/segmented";

const TOAST_OPTIONS = { position: "top-center" } as const;

const MODES: readonly McpToolApproval[] = ["auto", "prompt", "approve"];

/**
 * The tools of one connected MCP server, each with how a run may call it.
 * A mode change saves at once with ``PATCH``; a failed save puts the old mode back.
 */
export function McpToolApprovals({
  connection,
  onChange,
}: {
  connection: McpConnection;
  onChange: (connection: McpConnection) => void;
}) {
  const [tools, setTools] = React.useState<McpTool[] | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [nonce, setNonce] = React.useState(0);
  const source = mcpConnectionSource(connection);

  React.useEffect(() => {
    let cancelled = false;
    setError(null);
    listMcpTools(connection.id, source)
      .then((res) => {
        if (!cancelled) setTools(res.tools);
      })
      .catch((err) => {
        if (!cancelled) setError(userErrorMessage(err, msg("connectors.mcp.tools_error")));
      });
    return () => {
      cancelled = true;
    };
  }, [connection.id, source, nonce]);

  const setMode = async (tool: string, mode: McpToolApproval) => {
    const before = tools?.find((t) => t.name === tool)?.approval;
    setTools((list) => list?.map((t) => (t.name === tool ? { ...t, approval: mode } : t)) ?? list);
    try {
      onChange(
        await updateMcpConnection(connection.id, { tool_approvals: { [tool]: mode } }, source),
      );
    } catch (err) {
      // Undo only this save: other tools, or a later save of this tool, keep their mode.
      if (before !== undefined) {
        setTools(
          (list) =>
            list?.map((t) =>
              t.name === tool && t.approval === mode ? { ...t, approval: before } : t,
            ) ?? list,
        );
      }
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    }
  };

  const options = MODES.map((mode) => ({ value: mode, label: msg(`connectors.mcp.mode.${mode}`) }));

  if (error) {
    return (
      <div className="mt-2 flex items-center justify-between gap-3 border-t border-border/50 pt-2">
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
        <RetryIconButton label={msg("connectors.retry")} onClick={() => setNonce((n) => n + 1)} />
      </div>
    );
  }
  if (tools === null) return <LoadingState className="py-4" />;
  if (tools.length === 0) {
    return (
      <p className="mt-2 border-t border-border/50 pt-2 text-xs text-muted-foreground">
        {msg("connectors.mcp.tools_empty")}
      </p>
    );
  }
  return (
    <ul
      aria-label={formatMsg("connectors.mcp.tools", { name: connection.title })}
      className="mt-2 flex flex-col gap-2 border-t border-border/50 pt-2"
    >
      {tools.map((tool) => (
        <li key={tool.name} className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-col">
            <span dir="ltr" className="truncate text-start font-mono text-xs text-foreground">
              {tool.name}
            </span>
            {tool.description && (
              <span dir="auto" className="line-clamp-2 text-[0.6875rem] text-muted-foreground">
                {tool.description}
              </span>
            )}
          </div>
          <Segmented
            size="sm"
            value={tool.approval}
            onChange={(mode) => void setMode(tool.name, mode)}
            options={options}
            label={formatMsg("connectors.mcp.tool_mode", { tool: tool.name })}
            className="w-56 shrink-0"
          />
        </li>
      ))}
    </ul>
  );
}
