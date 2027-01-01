"use client";

import { useState } from "react";

import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";
import { DownloadSimple } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { drawShareCard } from "../lib/share-picture";
import type { WrappedReport } from "../types";

/** The year on one card, to save as a picture or copy as text. Only counts, nothing from a chat. */
export function Finale({ report }: { report: WrappedReport }) {
  const [failed, setFailed] = useState(false);
  const number = new Intl.NumberFormat(getActiveIntlLocale(), { maximumFractionDigits: 0 });
  const heading = msg("wrapped.name", { year: report.year });
  const title = msg(`wrapped.title_${report.title}`);
  const stats = [
    { value: number.format(report.prompts), label: msg("wrapped.card_prompts") },
    { value: number.format(report.chatsDone), label: msg("wrapped.card_chats") },
    report.mainModels?.[0]
      ? { value: report.mainModels[0].model, label: msg("wrapped.card_model") }
      : { value: number.format(report.daily.length), label: msg("wrapped.card_days") },
    { value: number.format(Math.max(1, report.peakAgents)), label: msg("wrapped.card_agents") },
  ];
  const save = async () => {
    try {
      const url = URL.createObjectURL(
        await drawShareCard({ heading, title, stats, rtl: getActiveDir() === "rtl" }),
      );
      const link = document.createElement("a");
      link.href = url;
      link.download = `skynet-${report.year}.png`;
      link.click();
      URL.revokeObjectURL(url);
      setFailed(false);
    } catch {
      setFailed(true);
    }
  };
  return (
    <div className="w-full space-y-4">
      <div className="flex items-center gap-1">
        <h3 className="flex-1 text-xl! font-semibold">{msg("wrapped.finale")}</h3>
        <TooltipButton tooltip={msg("wrapped.copy")}>
          <CopyButton
            size="icon-sm"
            className="text-muted-foreground hover:text-foreground"
            text={[
              `${heading}: ${title}`,
              ...stats.map(({ value, label }) => `${label}: ${value}`),
            ].join("\n")}
            ariaLabel={msg("wrapped.copy")}
            copiedAriaLabel={msg("wrapped.copied")}
          />
        </TooltipButton>
        <TooltipButton tooltip={msg("wrapped.save")}>
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={msg("wrapped.save")}
            className="text-muted-foreground hover:text-foreground"
            onClick={() => void save()}
          >
            <DownloadSimple aria-hidden="true" />
          </Button>
        </TooltipButton>
      </div>
      <div className="border border-border p-5 sm:p-8">
        <p className="text-sm text-muted-foreground">{heading}</p>
        <p className="pt-1 text-2xl font-semibold text-primary sm:text-3xl">{title}</p>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-5 pt-8">
          {stats.map(({ value, label }) => (
            <div key={label} className="flex min-w-0 flex-col-reverse">
              <dt className="text-xs text-muted-foreground sm:text-sm">{label}</dt>
              <dd className="text-xl font-semibold tabular-nums sm:text-3xl">
                <bdi>{value}</bdi>
              </dd>
            </div>
          ))}
        </dl>
      </div>
      {failed && (
        <p role="alert" className="text-sm text-destructive">
          {msg("wrapped.save_failed")}
        </p>
      )}
    </div>
  );
}
