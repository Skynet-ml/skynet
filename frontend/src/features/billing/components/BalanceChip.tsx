"use client";

import { AnimatedNumber } from "@/shared/ui/motion";
import { Plus } from "@/shared/ui/icons";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { Skeleton } from "@/shared/ui/skeleton";
import { formatMsg, msg } from "@/shared/lib/messages";
import { useLayoutHint } from "@/shared/lib/layout-hint";
import { cn } from "@/shared/lib/utils";
import { useLocale } from "@/shared/providers";
import { useSettingsActions } from "@/features/settings";
import { useHostedFeaturesAvailable } from "@/shared/hooks/use-hosted-features";
import { LINK_NEEDED_KEY, useBalance } from "../providers/balance-provider";
import { formatCentsUsd } from "../lib/wallet";

/**
 * Header balance chip: the spendable balance, with a tooltip.
 * A click opens Billing in settings.
 */
export function BalanceChip({ className }: { className?: string }) {
  const { shown, syncing } = useBalance();
  const { status, totalCents, loading, available, linkNeeded } = shown;
  const { locale } = useLocale();
  const { openTo } = useSettingsActions();
  const hostedAvailable = useHostedFeaturesAvailable();
  const wasUnlinked = useLayoutHint<boolean>(LINK_NEEDED_KEY) === true;

  // An unlinked Mac app has no wallet, so the header shows no chip.
  if (!hostedAvailable || linkNeeded) return null;

  if (loading) {
    if (wasUnlinked) return null;
    return (
      <Skeleton
        width={64}
        borderRadius={0}
        className="h-8 any-pointer-coarse:h-[44px]"
        containerClassName={cn("leading-none", className)}
      />
    );
  }

  const empty = available && status === "empty";
  const label = !available
    ? msg("billing.chip.unavailable")
    : empty
      ? msg("billing.chip.empty")
      : formatCentsUsd(totalCents, locale);

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          onClick={() => openTo("billing")}
          aria-label={formatMsg("billing.chip.aria", { p1: label })}
          aria-busy={syncing || undefined}
          data-setup="balance"
          className={cn(
            "inline-flex items-center gap-1.5 min-h-8 rounded-lg border px-2 py-1 text-xs font-semibold press duration-200 cursor-pointer any-pointer-coarse:min-h-11 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45",
            empty
              ? "border-primary-fill bg-primary-fill text-primary-foreground hover:border-primary hover:bg-primary"
              : "border-border/70 hover:bg-accent",
            !empty &&
              (available && status === "healthy" ? "text-foreground" : "text-muted-foreground"),
            className,
          )}
        >
          {empty && <Plus className="size-3.5" aria-hidden="true" />}
          <span
            dir="auto"
            className={cn("tabular-nums", syncing && "animate-pulse text-muted-foreground")}
          >
            {available && !empty ? (
              <AnimatedNumber
                value={totalCents}
                format={(value) => formatCentsUsd(value, locale)}
              />
            ) : (
              label
            )}
          </span>
        </button>
      </TooltipTrigger>
      <TooltipContent>{msg("billing.chip.tooltip")}</TooltipContent>
    </Tooltip>
  );
}
