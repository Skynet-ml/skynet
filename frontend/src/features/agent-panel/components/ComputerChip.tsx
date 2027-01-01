"use client";

import * as React from "react";

import { pressesCommand } from "@/shared/lib/key-rules";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { reachesControl } from "@/shared/ui/agent/composer-keys";
import { CaretDown, Check, Desktop } from "@/shared/ui/icons";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import type { StartComputer } from "../hooks/use-start-computer";
import { CHIP_CLASS } from "./workspace-chip-class";

/** The new chat's choice of the computer that it runs on. */
export function ComputerChip({
  computer: { choices, picked, name, missing, pick, reload },
  disabled,
}: {
  computer: StartComputer;
  disabled: boolean;
}) {
  const [open, setOpen] = React.useState(false);
  const buttonRef = React.useRef<HTMLButtonElement>(null);
  const change = (next: boolean) => {
    setOpen(next);
    if (next) reload();
  };
  // Both have no fixed key: without the engine's key rules they do nothing.
  const onKey = React.useEffectEvent((e: KeyboardEvent) => {
    const opens = pressesCommand(e, "composer.host", false);
    if (!opens && !pressesCommand(e, "composer.cycleHost", false)) return;
    if (disabled || !reachesControl(e, buttonRef.current)) return;
    e.preventDefault();
    if (opens) return change(true);
    const next = choices[(choices.findIndex(({ key }) => key === picked) + 1) % choices.length];
    if (next && next.key !== picked) pick(next.key);
  });
  React.useEffect(() => {
    // Before the editor, as the other keys of the message box: the user's rule wins.
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);
  return (
    <DropdownMenu open={open} onOpenChange={change}>
      <DropdownMenuTrigger asChild>
        <button
          ref={buttonRef}
          type="button"
          disabled={disabled}
          aria-label={formatMsg("agent.computer.choice", { name })}
          className={cn(CHIP_CLASS, "disabled:pointer-events-none disabled:opacity-50")}
        >
          <Desktop className="size-3.5 shrink-0" aria-hidden="true" />
          <bdi className="min-w-0 max-w-40 truncate">{name}</bdi>
          <CaretDown className="size-3 shrink-0 opacity-60" aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side="top" collisionPadding={8}>
        <DropdownMenuLabel>{msg("computer_links.start.computer")}</DropdownMenuLabel>
        {choices.map((choice) => (
          <DropdownMenuItem
            key={choice.key}
            role="menuitemradio"
            aria-checked={choice.key === picked}
            onSelect={() => pick(choice.key)}
          >
            <bdi className="min-w-0 flex-1 truncate">{choice.name}</bdi>
            {choice.key === picked && <Check aria-hidden="true" />}
          </DropdownMenuItem>
        ))}
        {missing.length > 0 && (
          <DropdownMenuLabel className="max-w-64 text-pretty font-normal">
            {msg("computer_links.start.missing", { names: missing.join(", ") })}
          </DropdownMenuLabel>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
