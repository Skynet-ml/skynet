"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { LinkedPort } from "@/features/local-engine/types";
import { portProblemText } from "@/features/machine-handoff/moved-chat";
import { openAddress } from "@/shared/lib/in-app-links";
import { msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Globe, X } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { PairedFields } from "@/shared/ui/paired-may";

const readPorts = () => engineCall<readonly LinkedPort[]>("computerLinks", "ports");

function readPort(text: string): number | null {
  const port = /^\d{1,5}$/.test(text.trim()) ? Number(text) : 0;
  return port >= 1 && port <= 65_535 ? port : null;
}

function OpenPorts({ environmentId, name }: { environmentId: string; name: string }) {
  const { data, failed, reload } = useEngineRead(readPorts);
  const [typed, setTyped] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const port = readPort(typed);
  const run = async (of: number, action: () => Promise<void>) => {
    setBusy(true);
    try {
      await action();
    } catch (error) {
      toast.error(portProblemText(error, name, of), { toastId: "linked-ports" });
    }
    await reload();
    setBusy(false);
  };
  const add = (of: number) =>
    run(of, async () => {
      const { localPort } = await engineCall<{ localPort: number }>("computerLinks", "openPort", environmentId, of);
      setTyped("");
      toast.success(msg("computer_links.ports.opened", { port: of, name, address: `localhost:${localPort}` }), {
        toastId: "linked-ports",
      });
    });
  const ports = data?.filter((one) => one.environmentId === environmentId);
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <PairedFields call="POST /local/engine/v1/computerLinks/openPort">
        <form
          className="flex gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (port !== null && !busy) void add(port);
          }}
        >
          <Input
            dir="ltr"
            inputMode="numeric"
            autoComplete="off"
            className="min-w-0 flex-1"
            aria-label={msg("computer_links.ports.field", { name })}
            placeholder={msg("computer_links.ports.placeholder")}
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
          />
          <Button type="submit" variant="outline" disabled={busy || port === null}>
            {msg("computer_links.ports.add")}
          </Button>
        </form>
      </PairedFields>
      {failed ? (
        <InlineErrorRow
          message={msg("computer_links.ports.failed")}
          action={<RetryIconButton label={msg("notifications.retry")} onClick={() => void reload()} />}
        />
      ) : !ports ? (
        <div role="status" aria-label={msg("computer_links.ports.loading")} className="py-2">
          <Bone className="h-4 w-2/5" />
        </div>
      ) : ports.length === 0 ? (
        <p className="py-2 text-sm text-muted-foreground">{msg("computer_links.ports.empty", { name })}</p>
      ) : (
        <ul className="flex max-h-[min(20rem,50dvh)] flex-col overflow-y-auto">
          {ports.map(({ port: there, localPort }) => {
            const address = `localhost:${localPort}`;
            return (
              <li key={there} className="flex items-center gap-1">
                <Button
                  variant="ghost"
                  size="sm"
                  className="min-w-0 flex-1 justify-start gap-2"
                  aria-label={msg("computer_links.ports.visit", { address })}
                  onClick={() => openAddress(`http://${address}`)}
                >
                  <Globe className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                  <bdi dir="ltr">{address}</bdi>
                  <span className="min-w-0 truncate text-xs text-muted-foreground">
                    {msg("computer_links.ports.from", { port: there })}
                  </span>
                </Button>
                <CopyButton
                  size="icon-sm"
                  text={`http://${address}`}
                  ariaLabel={msg("computer_links.ports.copy", { address })}
                />
                <PairedFields call="POST /local/engine/v1/computerLinks/closePort">
                  <TooltipButton tooltip={msg("machine_handoff.there.close_port")}>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      disabled={busy}
                      aria-label={msg("computer_links.ports.stop", { address })}
                      onClick={() =>
                        void run(there, () => engineCall<void>("computerLinks", "closePort", environmentId, there))
                      }
                    >
                      <X className="size-3.5" aria-hidden />
                    </Button>
                  </TooltipButton>
                </PairedFields>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** The ports of a linked computer that are open on this one. */
export function LinkedPortsDialog({
  environmentId,
  name,
  onClose,
}: {
  environmentId: string;
  name: string;
  onClose: () => void;
}) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md">
        <DialogTitleRow
          title={msg("computer_links.ports.title", { name })}
          description={msg("computer_links.ports.description")}
        />
        <OpenPorts environmentId={environmentId} name={name} />
      </DialogContent>
    </Dialog>
  );
}
