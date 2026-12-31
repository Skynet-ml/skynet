"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { FoundMcpServer } from "@/features/local-engine/types";
import { formatMsg, msg } from "@/shared/lib/messages";
import { DownloadSimple, X } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Spinner } from "@/shared/ui/spinner";

import { RowAction } from "./RowAction";

/** The servers that the CLIs on this computer have. The user checks each one in the form before it is saved. */
export function EngineMcpImport({
  onPick,
  onClose,
}: {
  onPick: (server: FoundMcpServer) => void;
  onClose: () => void;
}) {
  const [found, setFound] = React.useState<readonly FoundMcpServer[] | "failed" | null>(null);
  const [tries, setTries] = React.useState(0);
  React.useEffect(() => {
    let gone = false;
    engineCall<readonly FoundMcpServer[]>("mcp", "foundServers").then(
      (servers) => !gone && setFound(servers),
      () => !gone && setFound("failed"),
    );
    return () => {
      gone = true;
    };
  }, [tries]);
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border/50 px-3 py-2.5">
      <div className="flex items-center justify-between gap-3">
        <p className="text-xs text-muted-foreground">{msg("connectors.engine_mcp.import_hint")}</p>
        <RowAction label={msg("connectors.engine_mcp.import_close")} onClick={onClose}>
          <X className="size-4" />
        </RowAction>
      </div>
      {found === null ? (
        <Spinner size="sm" name="mcp-import" idle={null} />
      ) : found === "failed" ? (
        <InlineErrorRow
          message={msg("connectors.engine_mcp.import_failed")}
          action={
            <RetryIconButton
              label={msg("connectors.retry")}
              loading={false}
              onClick={() => {
                setFound(null);
                setTries((count) => count + 1);
              }}
            />
          }
        />
      ) : found.length === 0 ? (
        <p className="text-xs text-muted-foreground">{msg("connectors.engine_mcp.import_empty")}</p>
      ) : (
        found.map((server, index) => (
          // Two CLIs can each have a different server with one name.
          <div key={index} className="flex items-center justify-between gap-3">
            <div className="flex min-w-0 flex-col gap-0.5">
              <bdi className="break-all text-sm font-medium">{server.name}</bdi>
              {server.dropped.length > 0 && (
                <span className="text-xs text-muted-foreground">
                  {formatMsg("connectors.engine_mcp.import_dropped", {
                    settings: server.dropped.join(", "),
                  })}
                </span>
              )}
            </div>
            {server.state === "new" && server.setup ? (
              <RowAction
                label={formatMsg("connectors.engine_mcp.import_add", { name: server.name })}
                onClick={() => onPick(server)}
              >
                <DownloadSimple className="size-4" />
              </RowAction>
            ) : (
              <span className="shrink-0 text-xs text-muted-foreground">
                {server.state === "added"
                  ? msg("connectors.engine_mcp.import_added")
                  : msg("connectors.engine_mcp.import_unsupported")}
              </span>
            )}
          </div>
        ))
      )}
    </div>
  );
}
