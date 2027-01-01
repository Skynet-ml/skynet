"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { problemText } from "../text";

/** Uses a code from another computer, so that this one can use it. */
export function ConnectDialog({ onConnected }: { onConnected: () => void }) {
  const [open, setOpen] = React.useState(false);
  const [code, setCode] = React.useState("");
  const [connecting, setConnecting] = React.useState(false);
  const [problem, setProblem] = React.useState<string | null>(null);
  const change = (next: boolean) => {
    if (connecting) return;
    setOpen(next);
    // The code is a secret, so no closed dialog keeps it.
    setCode("");
    setProblem(null);
  };
  const connect = async () => {
    setConnecting(true);
    setProblem(null);
    try {
      const { name } = await engineCall<{ name: string }>("computerLinks", "connect", code.trim());
      toast.success(msg("computer_links.connect.done", { name }), { toastId: "computer-links" });
      setOpen(false);
      setCode("");
      onConnected();
    } catch (error) {
      setProblem(problemText(error instanceof EngineError ? error.reason : undefined));
    } finally {
      setConnecting(false);
    }
  };
  return (
    <>
      <Button size="sm" variant="outline" onClick={() => change(true)}>
        {msg("computer_links.connect.button")}
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={change}
        title={msg("computer_links.connect.title")}
        description={msg("computer_links.connect.description")}
        confirmLabel={msg("computer_links.connect.confirm")}
        cancelLabel={msg("computer_links.cancel")}
        confirmDisabled={!code.trim()}
        pending={connecting}
        pendingName="computer-link"
        onConfirm={() => void connect()}
      >
        <div className="flex min-w-0 flex-col gap-2">
          <Input
            type="password"
            autoComplete="off"
            spellCheck={false}
            dir="ltr"
            value={code}
            disabled={connecting}
            onChange={(event) => setCode(event.target.value)}
            aria-label={msg("computer_links.connect.code")}
            placeholder={msg("computer_links.connect.code")}
          />
          {problem && <InlineErrorRow message={problem} />}
        </div>
      </ConfirmDialog>
    </>
  );
}
