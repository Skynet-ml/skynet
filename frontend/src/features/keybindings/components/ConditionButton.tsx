"use client";

import * as React from "react";

import { worksSomewhere, type KeyCommand } from "@/shared/lib/key-rules";
import { formatMsg, msg } from "@/shared/lib/messages";
import type { KeyCondition } from "@/features/local-engine/types";
import { SlidersHorizontal } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { Segmented } from "@/shared/ui/segmented";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { commandName } from "../lib/command-names";
import {
  choicesOf,
  FACTS,
  MAX_CONDITION,
  parseCondition,
  textOfChoices,
  unknownNames,
  type Fact,
} from "../lib/condition";

const factName = (fact: Fact) =>
  ({
    terminalFocus: msg("keybindings.when.terminal"),
    editableFocus: msg("keybindings.when.editable"),
    isDesktop: msg("keybindings.when.desktop"),
    isMac: msg("keybindings.when.mac"),
  })[fact];

/** Where a shortcut works: a choice for each fact that Skynet knows, and the condition as text. */
export function ConditionButton({
  name,
  keys,
  when,
  busy,
  takenBy,
  onSave,
}: {
  name: string;
  keys: string;
  when: string;
  busy: boolean;
  /** The command that already uses these keys under this condition, or null. */
  takenBy: (condition: KeyCondition | undefined) => KeyCommand | null;
  onSave: (when: string) => void;
}) {
  const id = React.useId();
  const [open, setOpen] = React.useState(false);
  const [text, setText] = React.useState(when);
  const [problem, setProblem] = React.useState<string | null>(null);
  const condition = parseCondition(text);
  const choices = choicesOf(condition);
  const unknown = unknownNames(condition);
  const label = formatMsg("keybindings.when.edit", { name });

  const write = (next: string) => {
    setProblem(null);
    setText(next);
  };
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    // The popover is in the page's body, but React also gives its events to a form around the row.
    event.stopPropagation();
    if (condition === null) return setProblem(msg("keybindings.when.wrong"));
    if (!worksSomewhere({ key: keys, condition })) return setProblem(msg("keybindings.when.never"));
    const owner = takenBy(condition);
    if (owner)
      return setProblem(formatMsg("keybindings.when.taken", { name: commandName(owner) }));
    setOpen(false);
    if (text.trim() !== when) onSave(text.trim());
  };

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        if (next) write(when);
        setOpen(next);
      }}
    >
      <TooltipButton tooltip={label}>
        <PopoverTrigger asChild>
          <Button type="button" size="icon-sm" variant="ghost" aria-label={label} disabled={busy}>
            <SlidersHorizontal className="size-3.5" aria-hidden="true" />
          </Button>
        </PopoverTrigger>
      </TooltipButton>
      <PopoverContent align="end" className="w-80 rounded-none p-3" aria-label={label}>
        <form className="flex flex-col gap-3" onSubmit={submit} noValidate>
          {FACTS.map((fact) => (
            <div key={fact} className="flex items-center justify-between gap-3">
              <span className="min-w-0 text-xs">{factName(fact)}</span>
              <Segmented
                size="sm"
                square
                className="shrink-0"
                label={factName(fact)}
                value={
                  !choices ? null : choices[fact] === undefined ? "any" : choices[fact] ? "yes" : "no"
                }
                options={[
                  { value: "any", label: msg("keybindings.when.any"), disabled: !choices },
                  { value: "yes", label: msg("shared.agent.ui_yes"), disabled: !choices },
                  { value: "no", label: msg("shared.agent.ui_no"), disabled: !choices },
                ]}
                onChange={(value) =>
                  write(
                    textOfChoices({
                      ...choices,
                      [fact]: value === "any" ? undefined : value === "yes",
                    }),
                  )
                }
              />
            </div>
          ))}
          <div className="flex flex-col gap-1">
            <label htmlFor={`${id}-text`} className="text-xs">
              {msg("keybindings.when.text")}
            </label>
            <Input
              id={`${id}-text`}
              dir="ltr"
              className="rounded-none font-mono"
              value={text}
              maxLength={MAX_CONDITION}
              spellCheck={false}
              autoComplete="off"
              autoCapitalize="none"
              placeholder="!terminalFocus && isDesktop"
              aria-invalid={problem !== null}
              aria-describedby={`${id}-help`}
              onChange={(event) => write(event.target.value)}
            />
            <p id={`${id}-help`} className="text-xs text-muted-foreground text-pretty">
              {unknown.length > 0
                ? formatMsg("keybindings.when.unknown", { names: unknown.join(", ") })
                : msg("keybindings.when.help")}
            </p>
            {problem && (
              <p role="alert" className="text-xs text-destructive text-pretty">
                {problem}
              </p>
            )}
          </div>
          <Button type="submit" size="sm" className="self-end">
            {msg("local_engine.files.save")}
          </Button>
        </form>
      </PopoverContent>
    </Popover>
  );
}
