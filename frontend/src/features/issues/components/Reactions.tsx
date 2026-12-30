"use client";

import * as React from "react";

import type { IssueReaction } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Plus } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { REACTIONS } from "../lib/reactions";
import type { Reacts } from "../types";

const NAMED_PEOPLE = 3;

function whoReacted({ people, mine, count }: IssueReaction): string {
  const named = people.slice(0, NAMED_PEOPLE);
  const others = count - named.length - (mine ? 1 : 0);
  return [
    ...(mine ? [msg("issues.reaction.you")] : []),
    ...named,
    ...(others > 0 ? [msg("issues.reaction.others", { count: others })] : []),
  ].join(", ");
}

/** The reactions to an issue or to one comment, and a menu that adds one. */
export function Reactions({
  reactions,
  onReact,
}: {
  /** Null when the tracker has no reactions. */
  reactions: readonly IssueReaction[] | null;
  /** Missing when this account cannot react. */
  onReact?: Reacts;
}) {
  const [open, setOpen] = React.useState(false);
  if (!reactions || (!reactions.length && !onReact)) return null;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-1">
      {REACTIONS.map(({ content, emoji, nameKey }) => {
        const one = reactions.find((reaction) => reaction.content === content);
        if (!one) return null;
        return (
          <TooltipButton key={content} tooltip={whoReacted(one)}>
            <Button
              type="button"
              size="sm"
              variant="outline"
              aria-pressed={one.mine}
              aria-label={`${msg(nameKey)}, ${one.count}`}
              // Not `disabled`: the names stay readable for a reader without the right to react.
              aria-disabled={!onReact}
              className={cn(
                "h-7 gap-1.5 px-2 tabular-nums max-lg:min-h-11",
                one.mine && "bg-accent",
                !onReact && "cursor-default",
              )}
              onClick={() => onReact?.(content, !one.mine)}
            >
              <span aria-hidden>{emoji}</span>
              {one.count}
            </Button>
          </TooltipButton>
        );
      })}
      {onReact && (
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label={msg("issues.reaction.add")}
              title={msg("issues.reaction.add")}
              className="text-muted-foreground max-lg:size-11"
            >
              <Plus />
            </Button>
          </PopoverTrigger>
          <PopoverContent align="start" className="flex w-auto flex-wrap gap-0.5 p-1">
            {REACTIONS.map(({ content, emoji, nameKey }) => {
              const mine = reactions.some((one) => one.content === content && one.mine);
              return (
                <Button
                  key={content}
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  aria-label={msg(nameKey)}
                  title={msg(nameKey)}
                  aria-pressed={mine}
                  className={cn("max-lg:size-11", mine && "bg-accent")}
                  onClick={() => {
                    setOpen(false);
                    onReact(content, !mine);
                  }}
                >
                  <span aria-hidden>{emoji}</span>
                </Button>
              );
            })}
          </PopoverContent>
        </Popover>
      )}
    </div>
  );
}
