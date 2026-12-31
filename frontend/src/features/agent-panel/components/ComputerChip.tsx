"use client";

import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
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
  return (
    <DropdownMenu onOpenChange={(open) => open && reload()}>
      <DropdownMenuTrigger asChild>
        <button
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
