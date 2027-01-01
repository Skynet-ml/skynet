"use client";

import * as React from "react";
import { msg } from "@/shared/lib/messages";
import { optionValue, setOptionPick, useOptionPicks } from "@/shared/lib/model-options";
import { cn } from "@/shared/lib/utils";
import type { ModelOption } from "@/shared/types/api";
import { CaretRight, Check } from "@/shared/ui/icons";
import {
  DropdownMenuItem,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Switch } from "@/shared/ui/primitives/switch";

/** The name of an option: ours for the known ones, else the CLI's own. */
function optionLabel(option: ModelOption): string {
  switch (option.id) {
    case "service_tier":
      return msg("agent.model_menu.option_service_tier");
    case "thinking":
      return msg("agent.model_menu.option_thinking");
    case "agent":
      return msg("agent.model_menu.option_agent");
    default:
      return option.label;
  }
}

/** The controls for the options that `model` lists, as rows of the model menu. A pick applies from the next message. */
export function ModelOptions({ model, options }: { model: string; options: readonly ModelOption[] }) {
  const picks = useOptionPicks()[model];
  return (
    <div className="border-t border-border/60 py-1">
      {options.map((option) => {
        const label = optionLabel(option);
        const value = optionValue(option, picks);
        if (option.type === "boolean")
          return (
            <div
              key={option.id}
              className="flex items-center justify-between gap-3 px-3 py-1.5"
              // Radix menus trap Tab and pick a row on Space and Enter; the switch keeps these keys.
              onKeyDown={(e) => {
                if (e.key === "Tab" || e.key === " " || e.key === "Enter") e.stopPropagation();
              }}
            >
              <span aria-hidden className="truncate text-xs text-muted-foreground" dir="auto">
                {label}
              </span>
              <Switch
                checked={value === true}
                onCheckedChange={(on) => setOptionPick(model, option.id, on)}
                aria-label={label}
              />
            </div>
          );
        const current = option.choices.find((choice) => choice.id === value);
        return (
          <DropdownMenuSub key={option.id}>
            <DropdownMenuSubTrigger className="rounded-none px-3 text-xs">
              <span className="flex-1 truncate text-start text-muted-foreground" dir="auto">
                {label}
              </span>
              <span className="max-w-40 truncate" dir="auto">
                {current?.label ?? msg("agent.model_menu.effort_default")}
              </span>
              <CaretRight className="size-3 text-muted-foreground rtl:-scale-x-100" aria-hidden="true" />
            </DropdownMenuSubTrigger>
            <DropdownMenuSubContent className="max-h-72 w-60 overflow-y-auto">
              {option.choices.map((choice) => (
                <DropdownMenuItem
                  key={choice.id}
                  data-current={choice.id === value || undefined}
                  onSelect={(e) => {
                    e.preventDefault();
                    setOptionPick(model, option.id, choice.id);
                  }}
                >
                  <span className="flex min-w-0 flex-1 flex-col" dir="auto">
                    <span className={cn("truncate", choice.id === value && "font-medium")}>{choice.label}</span>
                    {choice.description && (
                      <span className="text-xs text-muted-foreground">{choice.description}</span>
                    )}
                  </span>
                  <Check className={cn("size-4 shrink-0 text-primary", choice.id !== value && "invisible")} />
                </DropdownMenuItem>
              ))}
            </DropdownMenuSubContent>
          </DropdownMenuSub>
        );
      })}
    </div>
  );
}
