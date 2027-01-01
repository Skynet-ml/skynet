"use client";

import * as React from "react";

import type { JoinRequest } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";

import type { Connect } from "../hooks/use-connect";

/**
 * Lets the person compare the code of a computer that asks to join the account, and decide.
 * `opened` is the request that the person opened, and `now` is the same one as the service gives it now.
 */
export function JoinDialog({
  opened,
  now,
  connect,
  onClose,
  onDone = onClose,
}: {
  opened: JoinRequest;
  now: JoinRequest | undefined;
  connect: Connect;
  onClose: () => void;
  onDone?: () => void;
}) {
  const gone = !now?.waits;
  // Nothing is put off when the request went away by itself.
  const close = gone ? onDone : onClose;
  // A request that got another key after the person read its code is not the computer they looked at.
  const code = now?.code === opened.code ? opened.code : null;
  const decide = async (work: Promise<unknown>, after: () => void) => {
    if ((await work) === "done") after();
  };
  const facts = [
    msg("t3_connect.join.reported", { name: opened.name }),
    msg("t3_connect.join.system", { system: opened.system, version: opened.version }),
    ...(opened.seenFrom ? [msg("t3_connect.join.seen_from", { place: opened.seenFrom })] : []),
  ];
  return (
    <Dialog open onOpenChange={(next) => !next && !connect.changing && close()}>
      <DialogContent className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md">
        <DialogTitleRow title={msg("t3_connect.join.title")} description={msg("t3_connect.join.body")} />
        {gone ? (
          <p role="status" className="text-sm text-pretty text-foreground">
            {msg("t3_connect.join.gone")}
          </p>
        ) : code ? (
          <div className="flex flex-col gap-1">
            <p dir="ltr" className="text-center font-mono text-2xl text-foreground">
              {code}
            </p>
            <p className="text-center text-sm text-pretty text-foreground">{msg("t3_connect.join.compare")}</p>
          </div>
        ) : (
          <InlineErrorRow message={msg("t3_connect.join.mismatch")} />
        )}
        <ul className="flex flex-col gap-1 text-xs text-muted-foreground">
          {facts.map((fact) => (
            <li key={fact} dir="auto" className="break-words">
              {fact}
            </li>
          ))}
        </ul>
        <div className="flex flex-wrap justify-end gap-2">
          <Button size="sm" variant="ghost" disabled={connect.changing} onClick={close}>
            {msg("t3_connect.join.not_now")}
          </Button>
          {!gone && (
            <Button
              size="sm"
              variant="outline"
              disabled={connect.changing}
              onClick={() => void decide(connect.rejectJoin(opened.id), onClose)}
            >
              {msg("t3_connect.join.reject")}
            </Button>
          )}
          {!gone && code && (
            <Button
              size="sm"
              disabled={connect.changing}
              onClick={() => void decide(connect.allowJoin(opened.id, code), onDone)}
            >
              {msg("t3_connect.join.add")}
            </Button>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
