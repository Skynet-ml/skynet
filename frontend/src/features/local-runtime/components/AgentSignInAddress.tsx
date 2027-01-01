"use client";

import * as React from "react";
import { EngineError, engineCall } from "@/features/local-engine";
import { formatMsg, msg } from "@/shared/lib/messages";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { SignIn } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { PairedFields } from "@/shared/ui/paired-may";
import type { EngineAccountInfo } from "../lib/engine-accounts";

/** The agent gives the address, so only a web page may open. */
const isWebPage = (url: string) => /^https?:\/\//i.test(url);

/** A web page that an agent asks the user to open, in the middle of its work. Nothing opens before the click. */
export function AgentSignInAddress({
  account,
  className,
}: {
  account: EngineAccountInfo | undefined;
  className?: string;
}) {
  // The engine's next list takes the address away; until then the answered one stays hidden.
  const [answered, setAnswered] = React.useState<string | null>(null);
  const [failed, setFailed] = React.useState<{ id: string; gone: boolean } | null>(null);
  const address = account?.signInAddress;
  if (!account || !address || answered === address.id) return null;
  const open = async () => {
    const { id, url } = address;
    setFailed(null);
    window.open(url, "_blank", "noopener,noreferrer");
    try {
      if (await engineCall<boolean>("providers", "acceptSignInAddress", account.account, id)) setAnswered(id);
      else setFailed({ id, gone: true });
    } catch (error) {
      setFailed({ id, gone: error instanceof EngineError && error.code === "not_found" });
    }
  };
  return (
    <div className={className}>
      <div role="status" className="flex flex-col gap-1.5 text-xs text-muted-foreground">
        <div className="flex flex-wrap items-center gap-2">
          <SignIn className="size-3.5 shrink-0" aria-hidden="true" />
          <span className="min-w-0 flex-1">
            {formatMsg("local_providers.address.title", { name: `⁨${account.name}⁩` })}
          </span>
          {isWebPage(address.url) && (
            <PairedFields call="POST /local/engine/v1/providers/acceptSignInAddress">
              <Button type="button" variant="outline" size="xs" onClick={() => void open()}>
                {msg("local_providers.address.open")}
              </Button>
            </PairedFields>
          )}
        </div>
        {address.message && (
          <p dir="auto" className="break-words">
            {address.message}
          </p>
        )}
        <p dir="ltr" className="break-all text-start font-mono">
          {address.url}
        </p>
        {failed?.id === address.id && (
          <InlineErrorRow
            message={msg(failed.gone ? "local_providers.address.gone" : "local_providers.address.failed")}
          />
        )}
      </div>
    </div>
  );
}
