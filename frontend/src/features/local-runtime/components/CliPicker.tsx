"use client";

/* The full-width CLI dropdown at the top of the CLI providers and Usage tabs. */

import type { ReactNode } from "react";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Plus } from "@/shared/ui/icons";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { StatusPill, type StatusTone } from "@/shared/ui/status-badge";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

export interface CliPickerOption {
  id: string;
  name: string;
  logo: ReactNode;
  /** What the CLI needs before use, such as "Sign in". */
  state?: { tone: StatusTone; text: string };
}

// The last item runs an action; no provider has this id.
const ADD = "add-agent";
// The item's text fills the row, so the state sits at its end.
const FILL = "[&>span:first-child]:min-w-0 [&>span:first-child]:flex-1";

export function CliPicker({
  value,
  options,
  onChange,
  onAdd,
}: {
  value: string;
  options: readonly CliPickerOption[];
  onChange: (id: string) => void;
  /** Shows "Add an agent" as the last item. */
  onAdd?: () => void;
}) {
  return (
    <Select value={value} onValueChange={(id) => (id === ADD ? onAdd?.() : onChange(id))}>
      <SelectTrigger
        size="sm"
        aria-label={msg("localUsage.cliToggle")}
        className={cn(TOUCH_FIELD_SM, "w-full min-w-0", FILL)}
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent className="max-h-[min(var(--radix-select-content-available-height),24rem)]">
        {options.map((option) => (
          <SelectItem key={option.id} value={option.id} className={FILL}>
            <span className="flex w-full min-w-0 items-center gap-2">
              {option.logo}
              <span className="min-w-0 flex-1 truncate text-start rtl:text-right" dir="auto">
                {option.name}
              </span>
              {option.state && (
                <StatusPill tone={option.state.tone}>{option.state.text}</StatusPill>
              )}
            </span>
          </SelectItem>
        ))}
        {onAdd && (
          <SelectItem value={ADD}>
            <span className="flex items-center gap-2">
              {/* As wide as a logo, so the text lines up with the names. */}
              <span className="grid size-5 shrink-0 place-items-center">
                <Plus aria-hidden="true" />
              </span>
              {msg("cli_settings.add_agent")}
            </span>
          </SelectItem>
        )}
      </SelectContent>
    </Select>
  );
}
