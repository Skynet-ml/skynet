"use client";

import { Trash, Tray } from "@/shared/ui/icons";
import { msg } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import type { ModelParts } from "./model-parts";
import { splitPastes } from "./pasted-text";
import type { ModelTag } from "./types";

/** A draft that the user put aside, with the places of its tags and parts in the text. */
export interface StashedDraft {
  id: string;
  text: string;
  tags: readonly ModelTag[];
  parts: ModelParts;
}

export type StashResult = "saved" | "full" | "failed";

export interface DraftStash {
  /** Newest first. */
  entries: readonly StashedDraft[];
  save: (draft: Omit<StashedDraft, "id">) => StashResult;
  remove: (id: string) => void;
}

/** The composer's list of stashed drafts: a click puts one back in the composer. */
export function DraftStashMenu({
  entries,
  open,
  onOpenChange,
  onRestore,
  onRemove,
  disabled,
  className,
}: {
  entries: readonly StashedDraft[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRestore: (entry: StashedDraft) => void;
  onRemove: (id: string) => void;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <TooltipButton tooltip={msg("agent.stash.open")} side="top">
        <PopoverTrigger asChild>
          <Button
            type="button"
            size={null}
            variant="ghost"
            disabled={disabled}
            className={className}
            aria-label={msg("agent.stash.open")}
          >
            <Tray className="size-5" />
          </Button>
        </PopoverTrigger>
      </TooltipButton>
      <PopoverContent
        side="top"
        align="start"
        className="w-80 max-w-[calc(100vw-1.5rem)] p-1"
        aria-label={msg("agent.stash.open")}
      >
        <ul className="max-h-72 overflow-y-auto">
          {entries.map((entry) => {
            const { text, pastes } = splitPastes(entry.text);
            return (
              <li key={entry.id} className="flex items-center gap-1 hover:bg-accent/60">
                <button
                  type="button"
                  dir="auto"
                  onClick={() => onRestore(entry)}
                  className="min-w-0 flex-1 cursor-pointer truncate px-2 py-1.5 text-start text-sm"
                >
                  {text.trim() || pastes[0]}
                </button>
                <TooltipButton tooltip={msg("agent.stash.delete")} side="top">
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    onClick={() => onRemove(entry.id)}
                    aria-label={msg("agent.stash.delete")}
                  >
                    <Trash className="size-3.5" />
                  </Button>
                </TooltipButton>
              </li>
            );
          })}
        </ul>
      </PopoverContent>
    </Popover>
  );
}
