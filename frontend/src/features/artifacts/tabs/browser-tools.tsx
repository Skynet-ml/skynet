"use client";

/*
 * The tools of the built-in browser that work on the page: the find bar, and the row that shows
 * while the user points at a part of the page. The native page draws over every web element, so
 * both take a row above it.
 */

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CaretDown, CaretUp, Crosshair, X } from "@/shared/ui/icons";
import { PANE_INPUT_CLASS } from "@/shared/ui/list-row";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import type { BrowserCommand, BrowserState } from "./browser-state";

const ROW =
  "flex h-[38px] shrink-0 items-center border-b border-border bg-[var(--surface-1)] px-2 text-[13px] text-muted-foreground";

/** Searches the words in the page. `turn` changes with each press of the find key. */
export function FindBar({
  turn,
  found,
  run,
  onClose,
}: {
  turn: number;
  found: BrowserState["found"];
  run: (command: BrowserCommand) => void;
  onClose: () => void;
}) {
  const [text, setText] = React.useState("");
  const input = React.useRef<HTMLInputElement>(null);
  React.useEffect(() => {
    input.current?.focus();
    input.current?.select();
  }, [turn]);
  const latest = React.useRef(run);
  React.useLayoutEffect(() => {
    latest.current = run;
  });
  // The marks in the page end with the bar, also when the tab hides.
  React.useEffect(() => () => latest.current({ type: "find", text: "", forward: true }), []);
  const find = (words: string, forward: boolean) => run({ type: "find", text: words, forward });
  const none = found?.count === 0;
  const step = (label: string, forward: boolean, icon: React.ReactNode) => (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        size="icon-xs"
        variant="ghost"
        aria-label={label}
        disabled={!text || none}
        onClick={() => find(text, forward)}
      >
        {icon}
      </Button>
    </TooltipButton>
  );
  return (
    <div role="search" className={cn(ROW, "gap-1")}>
      <input
        ref={input}
        value={text}
        placeholder={msg("shared.code_editor.find.placeholder")}
        aria-label={msg("shared.code_editor.find.open")}
        spellCheck={false}
        autoComplete="off"
        className={cn(PANE_INPUT_CLASS, "min-w-0 flex-1")}
        onChange={(event) => {
          setText(event.target.value);
          find(event.target.value, true);
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape") onClose();
          else if (event.key === "Enter" && text) find(text, !event.shiftKey);
          else return;
          event.preventDefault();
          event.stopPropagation();
        }}
      />
      <span role="status" className="shrink-0 px-1 text-xs tabular-nums">
        {text && found
          ? none
            ? msg("shared.code_editor.find.no_results")
            : formatMsg("shared.code_editor.find.count", { current: found.at, total: found.count })
          : null}
      </span>
      {step(msg("shared.code_editor.find.previous"), false, <CaretUp aria-hidden />)}
      {step(msg("shared.code_editor.find.next"), true, <CaretDown aria-hidden />)}
      <TooltipButton tooltip={msg("shared.code_editor.find.close")}>
        <Button
          type="button"
          size="icon-xs"
          variant="ghost"
          aria-label={msg("shared.code_editor.find.close")}
          onClick={onClose}
        >
          <X aria-hidden />
        </Button>
      </TooltipButton>
    </div>
  );
}

/** Tells the user to point at a part of the page, until they do or cancel. */
export function PickRow({ onCancel }: { onCancel: () => void }) {
  return (
    <div role="status" className={cn(ROW, "gap-2.5 px-3")}>
      <Crosshair aria-hidden className="size-4 shrink-0" />
      <span className="min-w-0 flex-1 truncate">{msg("agent.browser.pick_hint")}</span>
      <button
        type="button"
        className="border border-border px-3 py-1 text-[12.5px] text-foreground hover:bg-accent"
        onClick={onCancel}
      >
        {msg("shared.agent.cancel")}
      </button>
    </div>
  );
}
