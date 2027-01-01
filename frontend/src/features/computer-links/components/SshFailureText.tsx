"use client";

import type { SshFailure } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";

/** Why SSH did not lead to the computer, and what helps. */
export function SshFailureText({ host, failure }: { host: string; failure: SshFailure }) {
  return (
    <div className="flex min-w-0 flex-col gap-2 pb-2">
      <InlineErrorRow message={msg(`computer_links.ssh.problem.${failure.reason}`, { host })} />
      {failure.command && (
        <div className="flex min-w-0 items-center gap-2">
          <code dir="ltr" className="min-w-0 flex-1 rounded-md bg-muted px-2 py-1 text-start text-xs break-all">
            {failure.command}
          </code>
          <CopyButton text={failure.command} ariaLabel={msg("computer_links.ssh.copy")} />
        </div>
      )}
      {failure.detail && (
        <pre dir="ltr" className="max-h-32 overflow-auto text-start text-xs whitespace-pre-wrap text-muted-foreground">
          {failure.detail}
        </pre>
      )}
    </div>
  );
}
