"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall, useEngineRead } from "@/features/local-engine";
import type { ServerThere } from "@/features/local-engine/types";
import { openAddress } from "@/shared/lib/in-app-links";
import { msg } from "@/shared/lib/messages";
import { Globe, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";

const EVERY_MS = 10_000;
const REASONS = ["offline", "not_linked", "gone", "old_app", "tunnel_off", "no_port"] as const;

/** The servers that the chat runs on the other computer. A click brings the port to this computer and opens the page. */
export function ThereServers({ chatId, name }: { chatId: string; name: string }) {
  const read = React.useCallback(() => engineCall<readonly ServerThere[] | null>("movedChat", "servers", chatId), [chatId]);
  const { data, reload } = useEngineRead(read, EVERY_MS);
  const [busy, setBusy] = React.useState<number | null>(null);
  if (!data?.length) return null;
  const run = async (port: number, action: () => Promise<void>) => {
    setBusy(port);
    try {
      await action();
    } catch (error) {
      const reason = REASONS.find((known) => error instanceof EngineError && error.reason === known) ?? "port_failed";
      toast.error(msg(`machine_handoff.there.${reason}`, { name, port }), { toastId: "machine-handoff" });
    }
    await reload();
    setBusy(null);
  };
  const open = (port: number) =>
    run(port, async () => {
      const { localPort } = await engineCall<{ localPort: number }>("movedChat", "openPort", chatId, port);
      openAddress(`http://localhost:${localPort}`);
    });
  const close = (port: number) => run(port, () => engineCall<void>("movedChat", "closePort", chatId, port));
  return (
    <ul aria-label={msg("machine_handoff.there.servers", { name })} className="flex max-h-28 flex-col overflow-y-auto">
      {data.map(({ port, name: program, localPort }) => (
        <li key={port} className="flex items-center gap-1">
          <TooltipButton tooltip={msg("machine_handoff.there.open_port")}>
            <Button
              variant="ghost"
              size="sm"
              className="min-w-0 flex-1 justify-start gap-2"
              disabled={busy !== null}
              aria-label={msg("machine_handoff.there.open_port_label", { port })}
              onClick={() => void open(port)}
            >
              <Globe className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
              <bdi dir="ltr">{`localhost:${port}`}</bdi>
              <span className="min-w-0 truncate text-xs text-muted-foreground">
                {localPort === null ? <bdi>{program}</bdi> : msg("machine_handoff.there.port_open", { port: localPort })}
              </span>
            </Button>
          </TooltipButton>
          {localPort !== null && (
            <TooltipButton tooltip={msg("machine_handoff.there.close_port")}>
              <Button
                variant="ghost"
                size="icon-sm"
                disabled={busy !== null}
                aria-label={msg("machine_handoff.there.close_port_label", { port })}
                onClick={() => void close(port)}
              >
                <X className="size-3.5" aria-hidden />
              </Button>
            </TooltipButton>
          )}
        </li>
      ))}
    </ul>
  );
}
