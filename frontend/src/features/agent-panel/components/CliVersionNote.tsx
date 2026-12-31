"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { type EngineAccountInfo, PROVIDERS_CHANGED_EVENT, providerOfEngineAccount } from "@/features/local-runtime";
import { runCliLabel } from "@/shared/lib/cli-providers";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Warning, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

// A closed note stays closed in every chat until the app loads again, or until the version changes.
const dismissed = new Set<string>();

/** Above the message box: the installed version of the chat's CLI is known to fail or is not supported. */
export function CliVersionNote({ account, className }: { account: EngineAccountInfo | undefined; className?: string }) {
  const [, redraw] = React.useReducer((count: number) => count + 1, 0);
  const [busy, setBusy] = React.useState(false);
  const problem = account?.incompatible;
  if (!problem) return null;
  const key = `${account.account}:${problem.status}:${account.version ?? ""}`;
  if (dismissed.has(key)) return null;
  const check = async () => {
    setBusy(true);
    try {
      await engineCall("providers", "refresh", account.account);
      window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
    } catch {
      toast.error(msg("agent.cli_version.check_failed"));
    } finally {
      setBusy(false);
    }
  };
  const isolate = (text: string) => `⁨${text}⁩`;
  return (
    <div className={className}>
      <div role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
        <Warning className="size-3.5 shrink-0" aria-hidden="true" />
        <span className="min-w-0 flex-1">
          {formatMsg(problem.status === "broken" ? "agent.cli_version.broken" : "agent.cli_version.unsupported", {
            cli: isolate(runCliLabel(providerOfEngineAccount(account.account))),
            version: isolate(account.version ?? ""),
          })}{" "}
          {problem.recommended &&
            formatMsg("agent.cli_version.recommended", { version: isolate(problem.recommended) })}
        </span>
        <Button type="button" variant="outline" size="xs" disabled={busy} aria-busy={busy} onClick={() => void check()}>
          {msg("agent.cli_version.check")}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label={msg("shared.dismiss")}
          onClick={() => {
            dismissed.add(key);
            redraw();
          }}
        >
          <X aria-hidden="true" />
        </Button>
      </div>
    </div>
  );
}
