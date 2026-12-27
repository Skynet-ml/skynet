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
import { latestCatalogModel } from "@/shared/lib/model-catalog";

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
  href,
}: {
  label: string;
  icon: React.ReactNode;
  children: React.ReactNode;
  className?: string;
  contentClassName?: string;
  /** A mouse click opens this page in a new tab; hover still shows the tip. */
  href?: string | null;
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
            else if (href) window.open(href, "_blank", "noopener,noreferrer");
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

// Three significant digits: two decimals would show $0.02475 as $0.02, 19% low.
const perMillion = (perToken: number | null | undefined) =>
  perToken == null
    ? msg("submit.modelpicker.speed.unknown")
    : msg("submit.modelpicker.detail.price", {
        price: (perToken * 1e6).toLocaleString(undefined, { maximumSignificantDigits: 3 }),
      });

function retention(model: CatalogModel): string {
  if (model.zero_retention) return msg("settings.model_privacy.zdr.label");
  if (model.zero_retention === false) return msg("submit.modelpicker.detail.retention_kept");
  return msg("submit.modelpicker.speed.unknown");
}

/**
 * One info icon per row; its tooltip holds price, context, vision, retention,
 * score and speed. A click on the icon opens the model's Artificial Analysis page.
 */
export function ModelDetailsTip({ model }: { model: CatalogModel }) {
  return (
    <RowIconTip
      label={msg("submit.modelpicker.details_label")}
      icon={<Info className="size-3.5" aria-hidden="true" />}
      href={model.artificial_analysis_url}
    >
      <ModelDetailsBody model={model} />
    </RowIconTip>
  );
}

/** The tip's rows. It mounts when the tip opens, so it reads speeds a later catalog fetch brought. */
function ModelDetailsBody({ model: listed }: { model: CatalogModel }) {
  const latest = latestCatalogModel(listed.value);
  const model = latest?.throughput_tps ? { ...listed, throughput_tps: latest.throughput_tps, ttft_ms: latest.ttft_ms } : listed;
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
    <>
      <span className="mb-1 block text-center font-medium" dir="ltr">
        {model.display_name || model.label}
      </span>
      <InfoRows rows={rows.map(([icon, label, value]) => ({ icon, label, value }))} />
      {model.artificial_analysis_url && (
        <span className="mt-1 block text-center text-xs text-muted-foreground">
          {msg("submit.modelpicker.detail.aa_click")}
        </span>
      )}
    </>
  );
}
