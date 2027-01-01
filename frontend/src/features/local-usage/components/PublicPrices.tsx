"use client";

import * as React from "react";

import { fetchWithAuthRetry } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { ArrowsClockwise } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import type { TokenReport } from "../lib/token-usage";

type Pricing = TokenReport["pricing"];

async function refreshPrices(): Promise<Pricing> {
  const res = await fetchWithAuthRetry(
    `${getRuntimeEnv().apiUrl}/local/cli-usage/prices/refresh`,
    { method: "POST" },
  );
  if (!res.ok) throw new Error(`model prices ${res.status}`);
  return (await res.json()) as Pricing;
}

/**
 * The date of the public model prices, and a button that reads them again. `onChanged` runs after new
 * prices came, because the costs change with them.
 */
export function PublicPrices({
  pricing,
  onChanged,
}: {
  /** The prices of the report on screen; null before the first report. */
  pricing: Pricing | null;
  onChanged: () => void;
}) {
  const [busy, setBusy] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  if (!pricing) return null;
  const refresh = async () => {
    setBusy(true);
    const next = await refreshPrices().catch(() => null);
    setBusy(false);
    setFailed(next?.status !== "fresh");
    if (next?.status === "fresh") onChanged();
  };
  return (
    <div className="flex flex-col gap-2">
      <SettingsRow
        icon={ArrowsClockwise}
        label={msg("localUsage.publicPrices.title")}
        description={
          pricing.fetched_at
            ? msg("localUsage.publicPrices.date", {
                date: new Intl.DateTimeFormat(getActiveIntlLocale(), {
                  dateStyle: "medium",
                  timeStyle: "short",
                }).format(new Date(pricing.fetched_at)),
              })
            : msg("localUsage.publicPrices.none")
        }
      >
        <Button size="sm" variant="outline" disabled={busy} aria-busy={busy} onClick={() => void refresh()}>
          {msg("localUsage.publicPrices.refresh")}
        </Button>
      </SettingsRow>
      {failed && <InlineErrorRow message={msg("localUsage.publicPrices.failed")} />}
    </div>
  );
}
