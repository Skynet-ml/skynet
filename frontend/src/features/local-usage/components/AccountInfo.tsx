"use client";

import type { CliProvider } from "@/features/billing";
import { cliLabel } from "@/features/local-runtime";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { Crown, Envelope, Info } from "@/shared/ui/icons";
import { InfoRows } from "@/shared/ui/info-rows";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import type { CliAccount } from "../lib/cli-usage";

/** An info icon whose tooltip names the account and plan the CLI is signed in as, or says the CLI does not report them. */
export function AccountInfo({ cli, account }: { cli: CliProvider; account: CliAccount | null }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={msg("localUsage.accountInfo")}
          className="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45"
        >
          <Info className="size-4" aria-hidden="true" />
        </button>
      </TooltipTrigger>
      <TooltipContent
        side="top"
        dir={getActiveDir()}
        className="max-w-(--radix-tooltip-content-available-width) text-start"
      >
        {account ? (
          <InfoRows
            rows={[
              { icon: Envelope, label: msg("localUsage.account"), value: account.email, dir: "ltr" },
              ...(account.plan ? [{ icon: Crown, label: msg("localUsage.plan"), value: account.plan, dir: "auto" as const }] : []),
            ]}
          />
        ) : (
          msg("localUsage.accountUnknown", { cli: cliLabel(cli) })
        )}
      </TooltipContent>
    </Tooltip>
  );
}
