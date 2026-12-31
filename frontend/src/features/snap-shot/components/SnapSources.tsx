"use client";

import { msg } from "@/shared/lib/messages";
import { Crosshair } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { sourceOf } from "../sources";

/** The captured windows of the draft. A click shows the text that goes to the agent with the picture. */
export function SnapSources({ names }: { names: readonly string[] }) {
  const shots = names.flatMap((name) => {
    const source = sourceOf(name);
    return source ? [{ name, source }] : [];
  });
  if (shots.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-2 px-3 pt-3">
      {shots.map(({ name, source: { app, title, text } }) => (
        <Popover key={name}>
          <PopoverTrigger asChild>
            <Button type="button" variant="outline" size="sm" className="max-w-full">
              <Crosshair aria-hidden />
              <span dir="auto" className="min-w-0 truncate">
                {title ? `${app} · ${title}` : app}
              </span>
            </Button>
          </PopoverTrigger>
          <PopoverContent side="top" align="start" className="w-80 max-w-[90vw] space-y-2">
            <p dir="auto" className="text-sm font-medium break-words">
              {title || app}
            </p>
            <p className="text-xs text-muted-foreground">
              {msg(text ? "snap_shot.source_text" : "snap_shot.source_no_text")}
            </p>
            {text && (
              <pre
                dir="auto"
                // The text scrolls, so the keyboard must reach it.
                tabIndex={0}
                className="max-h-60 overflow-auto font-sans text-xs break-words whitespace-pre-wrap"
              >
                {text.text}
              </pre>
            )}
            {text?.truncated && (
              <p className="text-xs text-muted-foreground">{msg("snap_shot.source_cut")}</p>
            )}
          </PopoverContent>
        </Popover>
      ))}
    </div>
  );
}
