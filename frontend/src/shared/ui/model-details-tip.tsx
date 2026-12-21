"use client";

import * as React from "react";
import {
  ArrowDown,
  ArrowUp,
  Brain,
  Eye,
  Gauge,
  Info,
  ShieldCheck,
  Stack,
  Timer,
} from "@/shared/ui/icons";
import type { Icon } from "@/shared/ui/icons";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { InfoRows } from "@/shared/ui/info-rows";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import type { CatalogModel } from "@/shared/types/api";

// The model details tip and the Artificial Analysis link, shared by the submit
// ModelPicker and the composer model menu (SKY-1361).

export const formatNumber = (value: number, digits: number) =>
  value.toLocaleString(undefined, { maximumFractionDigits: digits });

/**
 * An icon button beside a picker row that shows `children` in a tooltip on
 * hover, keyboard focus or tap (Radix tooltips ignore taps, so a click toggles
 * it too).
 */
export function RowIconTip({
  label,
  icon,
  children,
  className,
  contentClassName = "max-w-72 leading-relaxed",
}: {
  label: string;
  icon: React.ReactNode;
  children: React.ReactNode;
  className?: string;
  contentClassName?: string;
}) {
  const [open, setOpen] = React.useState(false);
  // Touch has no hover, so a tap toggles; a mouse click must not close the
  // tooltip its hover just opened.
  const pointerType = React.useRef("");
  return (
    <Tooltip open={open} onOpenChange={setOpen}>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={label}
          onPointerDown={(e) => {
            pointerType.current = e.pointerType;
          }}
          onClick={(e) => {
            e.preventDefault();
            if (pointerType.current === "touch") setOpen((v) => !v);
            else setOpen(true);
          }}
          className={cn(
            "flex min-h-[44px] w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:min-h-0 lg:size-6",
            className,
          )}
        >
          {icon}
        </button>
      </TooltipTrigger>
      <TooltipContent side="top" className={contentClassName} dir={getActiveDir()}>
        {children}
      </TooltipContent>
    </Tooltip>
  );
}

const perMillion = (perToken: number | null | undefined) =>
  perToken == null
    ? msg("submit.modelpicker.speed.unknown")
    : msg("submit.modelpicker.detail.price", { price: formatNumber(perToken * 1e6, 2) });

function retention(model: CatalogModel): string {
  if (model.zero_retention) return msg("settings.model_privacy.zdr.label");
  if (model.zero_retention === false) return msg("submit.modelpicker.detail.retention_kept");
  return msg("submit.modelpicker.speed.unknown");
}

/** One info icon per row; its tooltip holds price, context, vision, retention, score and speed. */
export function ModelDetailsTip({ model }: { model: CatalogModel }) {
  const unknown = msg("submit.modelpicker.speed.unknown");
  const rows: Array<[Icon, string, string]> = [
    [ArrowDown, msg("submit.modelpicker.detail.input"), perMillion(model.input_cost_per_token)],
    [ArrowUp, msg("submit.modelpicker.detail.output"), perMillion(model.output_cost_per_token)],
    [
      Stack,
      msg("submit.modelpicker.detail.context"),
      model.max_input_tokens
        ? msg("submit.modelpicker.detail.tokens", {
            tokens: model.max_input_tokens.toLocaleString(undefined, { notation: "compact" }),
          })
        : unknown,
    ],
    [
      Eye,
      msg("submit.modelpicker.detail.vision"),
      msg(
        model.supports_vision
          ? "submit.modelpicker.detail.vision_yes"
          : "submit.modelpicker.detail.vision_no",
      ),
    ],
    [ShieldCheck, msg("submit.modelpicker.detail.retention"), retention(model)],
    [
      Brain,
      msg("submit.modelpicker.detail.intelligence"),
      model.intelligence_index != null ? formatNumber(model.intelligence_index, 1) : unknown,
    ],
    [
      Gauge,
      msg("submit.modelpicker.speed_label"),
      model.throughput_tps
        ? msg("submit.modelpicker.stat.speed", { tps: formatNumber(model.throughput_tps, 0) })
        : unknown,
    ],
    [
      Timer,
      msg("submit.modelpicker.detail.first_token"),
      model.ttft_ms
        ? msg("submit.modelpicker.speed.seconds", { s: formatNumber(model.ttft_ms / 1000, 2) })
        : unknown,
    ],
  ];
  return (
    <RowIconTip
      label={msg("submit.modelpicker.details_label")}
      icon={<Info className="size-3.5" aria-hidden="true" />}
    >
      <span className="mb-1 block text-center font-medium" dir="ltr">
        {model.display_name || model.label}
      </span>
      <InfoRows rows={rows.map(([icon, label, value]) => ({ icon, label, value }))} />
    </RowIconTip>
  );
}

/** Artificial Analysis's own mark, so the link reads as their index at a glance. */
function AaLogo() {
  return (
    <svg viewBox="0 0 16 16" className="size-3.5" fill="#8842fd" aria-hidden="true">
      <path d="M13.982 16h1.996v-3.997h-3.992V16zM7.984 0 3.992 3.997H0v3.998h5.988L9.98 3.997h2.006V0zM7.984 7.995l-3.992 4.008H0V16h5.988l3.992-3.997h2.006V7.995zM15.978 7.995V3.997h-3.992v3.998h3.992" />
    </svg>
  );
}

/** A link icon beside the details icon that opens the model's Artificial Analysis page; nothing when there is none. */
export function AaLinkTip({ url }: { url: string | null | undefined }) {
  if (!url) return null;
  const label = msg("submit.modelpicker.detail.aa_link");
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={label}
          className="flex min-h-[44px] w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:min-h-0 lg:size-6"
        >
          <AaLogo />
        </a>
      </TooltipTrigger>
      <TooltipContent side="top" className="px-1.5 py-0.5">
        {label}
      </TooltipContent>
    </Tooltip>
  );
}
