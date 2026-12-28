"use client";

import { useEffect, useSyncExternalStore } from "react";
// The bare package, as in LocalCliUsagePanel: the stylesheet import would break the node tests.
import Skeleton from "react-loading-skeleton";

import { SUBSCRIPTION_CLIS } from "@/shared/lib/cli-providers";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { CliLogo } from "@/shared/ui/cli-logo";
import { Crown, Envelope, Info } from "@/shared/ui/icons";
import { InfoRows } from "@/shared/ui/info-rows";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { updateId } from "../lib/cli-update";
import type { CliAccount } from "../lib/cli-usage";
import { loadUpdates, readUpdates, subscribeUpdates } from "../lib/update-store";

/** The size of the row icons. */
const LOGO_SIZE = 14;

/** An info icon whose tooltip gives the account, the plan and the installed version of the CLI of one Usage tab. */
export function AccountInfo({ tab, account }: { tab: string; account: CliAccount | null }) {
  const { updates, checked } = useSyncExternalStore(subscribeUpdates, readUpdates, readUpdates);
  const version = updates.find((item) => item.id === updateId(tab))?.current;
  // The card also shows where no Usage panel loads the versions, such as the connect terminal.
  useEffect(() => {
    if (isLocalMode()) void loadUpdates();
  }, [tab]);
  // "Unknown" is a word of the page's language, so it takes no direction of its own.
  const row = (value: string | null | undefined, dir: "ltr" | "auto") =>
    value ? { value, dir } : { value: msg("localUsage.valueUnknown") };
  const cli = SUBSCRIPTION_CLIS.find((each) => each === tab);
  const logo = cli ? (
    <CliLogo cli={cli} size={LOGO_SIZE} />
  ) : (
    // The local logs call the CLI "grok"; its mark is under the agent's id.
    <ProviderLogo slug={tab === "grok" ? "acp:grok-build" : tab} size={LOGO_SIZE} />
  );
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          variant="ghost"
          size="icon-xs"
          className="text-muted-foreground hover:text-foreground"
          aria-label={msg("localUsage.accountInfo")}
        >
          <Info className="size-4" aria-hidden="true" />
        </Button>
      </TooltipTrigger>
      <TooltipContent
        side="top"
        dir={getActiveDir()}
        className="max-w-(--radix-tooltip-content-available-width) text-start"
      >
        <InfoRows
          rows={[
            { icon: Envelope, label: msg("localUsage.account"), ...row(account?.email, "ltr") },
            { icon: Crown, label: msg("localUsage.plan"), ...row(account?.plan, "auto") },
            {
              icon: logo,
              label: msg("localUsage.cliVersion"),
              ...(version || checked || !isLocalMode()
                ? row(version, "ltr")
                : { value: <Skeleton width={48} height={12} /> }),
            },
          ]}
        />
      </TooltipContent>
    </Tooltip>
  );
}
