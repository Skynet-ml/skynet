"use client";

import * as React from "react";
import { Minus, Plus } from "@/shared/ui/icons";
import { FOCUS_RING_INSET } from "@/shared/lib/focus-ring";
import { cn } from "@/shared/lib/utils";
import { msg } from "@/shared/lib/messages";
import { TOUCH_FIELD, TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { TooltipButton } from "@/shared/ui/tooltip-button";

// Inset: the box clips what its buttons paint outside themselves.
const STEP_BUTTON_CLASS = cn(
  "flex items-center justify-center h-full aspect-square shrink-0 text-muted-foreground hover:text-foreground hover:bg-accent/60 press duration-150 ease-out motion-reduce:transition-none disabled:opacity-30 disabled:cursor-not-allowed cursor-pointer",
  FOCUS_RING_INSET,
);

interface NumberInputProps {
  id?: string;
  value: number | "";
  onChange: (value: number) => void;
  /** Called when the field is emptied; without it the last value stands until a new one is typed. */
  onClear?: () => void;
  min?: number;
  max?: number;
  step?: number;
  className?: string;
  disabled?: boolean;
  /** ``"sm"`` for dense settings rows: 32px on desktop instead of 36px. */
  size?: "default" | "sm";
  /** Shown while the field is empty; the step buttons start from it. */
  placeholder?: number;
  /** Digits after the point. Defaults to two for a fractional step, none otherwise. */
  decimals?: number;
  /** The field's accessible name when no ``<label htmlFor>`` points at it. */
  "aria-label"?: string;
  "aria-invalid"?: boolean;
  "aria-describedby"?: string;
}

export function NumberInput({
  id,
  value,
  onChange,
  onClear,
  min,
  max,
  step = 1,
  className,
  disabled,
  size = "default",
  placeholder,
  decimals = step < 1 ? Math.max(String(step).split(".")[1]?.length ?? 0, 2) : 0,
  "aria-label": ariaLabel,
  "aria-invalid": ariaInvalid,
  "aria-describedby": ariaDescribedBy,
}: NumberInputProps) {
  const numValue = typeof value === "number" ? value : (placeholder ?? 0);
  const round = (n: number) => (decimals ? parseFloat(n.toFixed(decimals)) : n);
  const clamp = (n: number) => {
    if (min != null && n < min) return min;
    if (max != null && n > max) return max;
    return n;
  };
  const format = (n: number) => (decimals ? n.toFixed(decimals) : String(n));

  // The field owns its text while focused so a mid-edit value — an empty box, a
  // trailing "0.", "0.6" before its final digit — survives keystrokes instead of
  // being reparsed and reformatted out from under the caret on every change (the
  // old behaviour made a typed digit read as a tiny nudge rather than the number
  // you meant). External value changes are mirrored in only when not editing;
  // blur normalizes back to the canonical format.
  const [text, setText] = React.useState(typeof value === "number" ? format(value) : "");
  const editing = React.useRef(false);

  React.useEffect(() => {
    if (editing.current) return;
    setText(typeof value === "number" ? (decimals ? value.toFixed(decimals) : String(value)) : "");
  }, [value, decimals]);

  const commitText = (raw: string) => {
    if (raw === "") {
      onClear?.();
      return;
    }
    if (raw === ".") return;
    const n = parseFloat(raw);
    if (!isNaN(n)) onChange(round(clamp(n)));
  };

  const setValue = (next: number) => {
    onChange(next);
    setText(format(next));
  };

  // A step that would leave the range lands on its edge, so a coarse step
  // (256 tokens above a floor of 1) still reaches the floor and the ceiling.
  const decrement = () => {
    if (min != null && numValue <= min) return;
    setValue(clamp(round(numValue - step)));
  };

  const increment = () => {
    if (max != null && numValue >= max) return;
    setValue(clamp(round(numValue + step)));
  };

  return (
    <div
      data-slot="number-input"
      className={cn(
        "flex items-center rounded-xl border bg-background/75 backdrop-blur-sm overflow-hidden transition-[border-color,box-shadow] has-[input:focus-visible]:ring-[3px]",
        ariaInvalid
          ? "border-destructive has-[input:focus-visible]:ring-destructive/20"
          : "border-input/90 has-[input:focus-visible]:border-ring has-[input:focus-visible]:ring-ring/50",
        // On touch each of the three parts is at least 44px wide; a narrower field cuts off the plus.
        "[@media(any-pointer:coarse)]:min-w-[134px]",
        size === "sm" ? TOUCH_FIELD_SM : TOUCH_FIELD,
        disabled && "opacity-50 pointer-events-none",
        className,
      )}
    >
      <TooltipButton tooltip={msg("shared.number_input.decrease")}>
        <button
          type="button"
          onClick={decrement}
          disabled={disabled || (min != null && numValue <= min)}
          className={cn(STEP_BUTTON_CLASS, "rounded-s-[inherit]")}
          aria-label={msg("shared.number_input.decrease")}
        >
          <Minus className="size-3" />
        </button>
      </TooltipButton>
      <input
        id={id}
        aria-label={ariaLabel}
        aria-invalid={ariaInvalid}
        aria-describedby={ariaDescribedBy}
        type="text"
        inputMode={decimals ? "decimal" : "numeric"}
        value={text}
        placeholder={placeholder === undefined ? undefined : format(placeholder)}
        onFocus={() => {
          editing.current = true;
        }}
        onChange={(e) => {
          const raw = e.target.value.replace(/[^0-9.]/g, "");
          setText(raw);
          commitText(raw);
        }}
        onBlur={() => {
          editing.current = false;
          setText(typeof value === "number" ? format(value) : "");
        }}
        onKeyDown={(e) => {
          if (e.key === "ArrowUp") {
            e.preventDefault();
            increment();
          } else if (e.key === "ArrowDown") {
            e.preventDefault();
            decrement();
          }
        }}
        disabled={disabled}
        className="flex-1 min-w-0 h-full bg-transparent text-center text-base sm:text-sm tabular-nums outline-none placeholder:text-center placeholder:text-muted-foreground"
        dir="ltr"
      />
      <TooltipButton tooltip={msg("shared.number_input.increase")}>
        <button
          type="button"
          onClick={increment}
          disabled={disabled || (max != null && numValue >= max)}
          className={cn(STEP_BUTTON_CLASS, "rounded-e-[inherit]")}
          aria-label={msg("shared.number_input.increase")}
        >
          <Plus className="size-3" />
        </button>
      </TooltipButton>
    </div>
  );
}
