"use client";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Check, Minus, Plus } from "@/shared/ui/icons";
import type { HomeWidgetAction, HomeWidgetEdit } from "@/features/local-engine/types";
import type { HomeWidget, WidgetButton, WidgetElement, WidgetTone } from "../types";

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

const TAP =
  "cursor-pointer transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50";

interface Taps {
  /** A button that writes to the widget's chat has no use without it. */
  hasChat: boolean;
  onPress: (action: HomeWidgetAction) => void;
  onEdit: (edit: HomeWidgetEdit) => void;
}

/** The widget on a drawn phone home screen, at the size of the phone. Its buttons, checklists and counters work. */
export function PhonePreview({
  widget,
  onPress,
  onEdit,
}: { widget: HomeWidget } & Omit<Taps, "hasChat">) {
  const taps = { hasChat: widget.chat !== null, onPress, onEdit };
  return (
    <div
      role="group"
      aria-label={msg("home_widgets.preview", { name: widget.title })}
      className="w-64 shrink-0 border border-border bg-[var(--surface-3)] px-4 pt-8 pb-6"
    >
      <div
        dir="auto"
        className="flex h-52 flex-col gap-2 overflow-x-hidden overflow-y-auto border border-border/60 bg-background p-3 text-start"
      >
        <p className="truncate text-[0.6875rem] leading-4 font-medium text-muted-foreground">
          {widget.title}
        </p>
        {widget.elements.map((element, at) => (
          <Element key={at} at={at} element={element} taps={taps} />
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

function PressButton({ button, taps }: { button: WidgetButton; taps: Taps }) {
  const { action } = button;
  const look = cn(
    "block w-full truncate border border-border px-2 py-1 text-center text-xs font-medium",
    TAP,
    TEXT_TONE[button.tone ?? "primary"],
  );
  // An agent wrote the button, so it says what it does before the click.
  if (action.type === "url")
    return (
      <a href={action.url} target="_blank" rel="noopener noreferrer" title={action.url} className={look}>
        {button.label}
      </a>
    );
  const lost = action.type === "prompt" && !taps.hasChat;
  return (
    <button
      type="button"
      disabled={lost}
      title={lost ? msg("home_widgets.chat_gone") : action.type === "prompt" ? action.text : undefined}
      onClick={() => taps.onPress(action)}
      className={look}
    >
      {button.label}
    </button>
  );
}

function Element({ element, at, taps }: { element: WidgetElement; at: number; taps: Taps }) {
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
        <PressButton button={element} taps={taps} />
      );
    case "list":
      return (
        <ul className="flex flex-col gap-1.5 text-xs">
          {element.items.map((item, place) => (
            <li key={place} className="flex items-center gap-2">
              {element.toggleable ? (
                <button
                  type="button"
                  role="checkbox"
                  aria-checked={item.done ?? false}
                  aria-label={item.text}
                  onClick={() =>
                    taps.onEdit({ type: "item", element: at, item: place, text: item.text, done: !item.done })
                  }
                  className={cn("flex size-3.5 shrink-0 items-center justify-center border border-border", TAP)}
                >
                  {item.done && <Check className="size-2.5" aria-hidden="true" />}
                </button>
              ) : (
                item.done !== undefined && (
                  <span className="flex size-3.5 shrink-0 items-center justify-center border border-border">
                    {item.done && <Check className="size-2.5" />}
                  </span>
                )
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
          {element.items.map((item, place) => (
            <div key={place} className="min-w-0 flex-1">
              <Element element={item} at={at} taps={taps} />
            </div>
          ))}
        </div>
      );
    case "counter": {
      const { label, value, step = 1 } = element;
      const change = (next: number) => taps.onEdit({ type: "counter", element: at, label, value: next });
      return (
        <div className="flex items-center gap-2 text-xs">
          <span className="min-w-0 flex-1 truncate">{element.label}</span>
          <button
            type="button"
            aria-label={msg("home_widgets.count_down", { name: label })}
            onClick={() => change(value - step)}
            className={cn("p-0.5 text-muted-foreground", TAP)}
          >
            <Minus className="size-3.5" aria-hidden="true" />
          </button>
          <span className={cn("font-semibold tabular-nums", TEXT_TONE[element.tone ?? "primary"])}>
            {element.value}
          </span>
          <button
            type="button"
            aria-label={msg("home_widgets.count_up", { name: label })}
            onClick={() => change(value + step)}
            className={cn("p-0.5 text-muted-foreground", TAP)}
          >
            <Plus className="size-3.5" aria-hidden="true" />
          </button>
        </div>
      );
    }
  }
}
