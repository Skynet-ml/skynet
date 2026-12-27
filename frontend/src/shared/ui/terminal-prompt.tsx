"use client";

/*
 * A terminal line that runs an action, as a CLI prompt does: the line itself
 * takes Enter or a click, with no separate icon button. A return mark shows
 * while it has focus or the pointer, so the user sees that Enter runs it.
 */

import * as React from "react";
import { cn } from "@/shared/lib/utils";

/** Render the line's text as the action; Enter or a click runs it. */
export function TerminalPrompt({ className, children, ...props }: React.ComponentProps<"button">) {
  return (
    <button
      type="button"
      {...props}
      className={cn(
        "group/prompt cursor-pointer text-start outline-none transition-colors duration-150 hover:text-foreground focus:text-foreground disabled:cursor-default disabled:hover:text-inherit motion-reduce:transition-none",
        className,
      )}
    >
      {children}
      <span
        aria-hidden="true"
        className="ms-1.5 text-primary opacity-0 transition-opacity duration-150 group-hover/prompt:opacity-100 group-focus/prompt:opacity-100 group-disabled/prompt:opacity-0 motion-reduce:transition-none"
      >
        {"↵"}
      </span>
    </button>
  );
}
