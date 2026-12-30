"use client";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Check, Minus, Plus } from "@/shared/ui/icons";
import type { HomeWidget, WidgetElement, WidgetTone } from "../types";

const TEXT_TONE: Record<WidgetTone, string> = {
  primary: "text-foreground",
  secondary: "text-muted-foreground",
  accent: "text-primary",
  success: "text-[var(--success)]",
  warning: "text-[var(--warning)]",
  danger: "text-[var(--danger)]",
};

const TEXT_STYLE = {
  title: "text-sm font-semibold",
  body: "text-xs",
  caption: "text-[0.6875rem] leading-4",
  metric: "text-2xl leading-8 font-semibold tabular-nums",
};

/** The widget on a drawn phone home screen, at the size of the phone. It is a picture: no part works. */
export function PhonePreview({ widget }: { widget: HomeWidget }) {
  return (
    <div
      role="img"
      aria-label={msg("home_widgets.preview", { name: widget.title })}
      className="w-64 shrink-0 border border-border bg-[var(--surface-3)] px-4 pt-8 pb-6"
    >
      <div
        dir="auto"
        className="flex h-52 flex-col gap-2 overflow-hidden border border-border/60 bg-background p-3 text-start"
      >
        <p className="truncate text-[0.6875rem] leading-4 font-medium text-muted-foreground">
          {widget.title}
        </p>
        {widget.elements.map((element, at) => (
          <Element key={at} element={element} />
        ))}
      </div>
      <div aria-hidden="true" className="mt-5 grid grid-cols-4 gap-4">
        {[0, 1, 2, 3, 4, 5, 6, 7].map((app) => (
          <span key={app} className="aspect-square bg-foreground/10" />
        ))}
      </div>
    </div>
  );
}

function Element({ element }: { element: WidgetElement }) {
  switch (element.type) {
    case "text":
      return (
        <p
          className={cn(
            "min-w-0 [overflow-wrap:anywhere]",
            TEXT_STYLE[element.style ?? "body"],
            TEXT_TONE[element.tone ?? "primary"],
          )}
        >
          {element.text}
        </p>
      );
    case "gauge":
      return (
        <div className="flex min-w-0 flex-col gap-1 text-xs">
          <span className="flex justify-between gap-2">
            <span className="min-w-0 truncate text-muted-foreground">{element.label}</span>
            <span className="shrink-0 font-medium tabular-nums">
              {element.valueText ?? `${Math.round(element.value * 100)}%`}
            </span>
          </span>
          <span className={cn("block h-1.5 bg-foreground/10", TEXT_TONE[element.tone ?? "accent"])}>
            <span
              className="block h-full bg-current"
              style={{ width: `${Math.min(1, Math.max(0, element.value)) * 100}%` }}
            />
          </span>
        </div>
      );
    case "button":
      return (
        <span
          className={cn(
            "block truncate border border-border px-2 py-1 text-center text-xs font-medium",
            TEXT_TONE[element.tone ?? "primary"],
          )}
        >
          {element.label}
        </span>
      );
    case "list":
      return (
        <ul className="flex flex-col gap-1.5 text-xs">
          {element.items.map((item, at) => (
            <li key={at} className="flex items-center gap-2">
              {item.done !== undefined && (
                <span className="flex size-3.5 shrink-0 items-center justify-center border border-border">
                  {item.done && <Check className="size-2.5" />}
                </span>
              )}
              <span className={cn("min-w-0 flex-1 truncate", item.done && "text-muted-foreground")}>
                {item.text}
              </span>
              {item.detail && (
                <span className="shrink-0 text-muted-foreground tabular-nums">{item.detail}</span>
              )}
            </li>
          ))}
        </ul>
      );
    case "row":
      return (
        <div className="flex gap-3">
          {element.items.map((item, at) => (
            <div key={at} className="min-w-0 flex-1">
              <Element element={item} />
            </div>
          ))}
        </div>
      );
    case "counter":
      return (
        <div className="flex items-center gap-2 text-xs">
          <span className="min-w-0 flex-1 truncate">{element.label}</span>
          <Minus className="size-3.5 text-muted-foreground" />
          <span className={cn("font-semibold tabular-nums", TEXT_TONE[element.tone ?? "primary"])}>
            {element.value}
          </span>
          <Plus className="size-3.5 text-muted-foreground" />
        </div>
      );
  }
}
