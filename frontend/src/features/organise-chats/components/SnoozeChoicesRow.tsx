"use client";

import { useState } from "react";

import { msg } from "@/shared/lib/messages";
import { ClockCountdown, Plus, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import {
  MAX_SNOOZE_CHOICES,
  sameChoice,
  sortSnoozeChoices,
  type SnoozeChoice,
} from "../snooze-choices";
import { choiceLabel } from "../choice-label";
import { SnoozeChoiceForm } from "./SnoozeChoiceForm";

/** The user's own list for the Snooze menu, with the soonest first. */
export function SnoozeChoicesRow({
  choices,
  onChange,
}: {
  choices: readonly SnoozeChoice[] | null;
  onChange: (choices: SnoozeChoice[]) => void;
}) {
  const [adding, setAdding] = useState(false);
  const now = new Date();
  const full = (choices?.length ?? 0) >= MAX_SNOOZE_CHOICES;
  return (
    <>
      <SettingsRow
        inline
        icon={ClockCountdown}
        label={msg("organise_chats_settings.snooze")}
        description={msg("organise_chats_settings.snooze_description", { max: MAX_SNOOZE_CHOICES })}
      >
        {choices && !adding && !full && (
          <TooltipButton tooltip={msg("organise_chats_settings.add")}>
            <Button
              variant="ghost"
              size="icon-sm"
              className="text-muted-foreground hover:text-foreground"
              aria-label={msg("organise_chats_settings.add")}
              onClick={() => setAdding(true)}
            >
              <Plus aria-hidden />
            </Button>
          </TooltipButton>
        )}
      </SettingsRow>
      <ul className="flex flex-col pb-3 ps-7" aria-label={msg("organise_chats_settings.snooze")}>
        {!choices &&
          [1, 2, 3].map((row) => (
            <li key={row} className="flex h-9 items-center">
              <Bone className="h-3.5 w-32" />
            </li>
          ))}
        {choices?.length === 0 && !adding && (
          <li className="py-1.5 text-xs text-muted-foreground">{msg("organise_chats_settings.snooze_empty")}</li>
        )}
        {choices &&
          sortSnoozeChoices(choices, now).map(({ choice, passed }) => {
            const name = choiceLabel(choice, now);
            return (
              <li key={name} className="flex min-h-9 items-center gap-3 text-sm">
                <span className="min-w-0 flex-1">
                  {name}
                  {passed && (
                    <span className="ps-2 text-xs text-muted-foreground">{msg("organise_chats_settings.passed")}</span>
                  )}
                </span>
                <TooltipButton tooltip={msg("organise_chats_settings.remove", { name })}>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    className="text-muted-foreground hover:text-foreground"
                    aria-label={msg("organise_chats_settings.remove", { name })}
                    onClick={() => onChange(choices.filter((other) => !sameChoice(other, choice)))}
                  >
                    <X aria-hidden />
                  </Button>
                </TooltipButton>
              </li>
            );
          })}
        {full && <li className="py-1.5 text-xs text-muted-foreground">{msg("organise_chats_settings.full")}</li>}
        {choices && adding && (
          <li>
            <SnoozeChoiceForm
              isTaken={(choice) => choices.some((other) => sameChoice(other, choice))}
              onAdd={(choice) => {
                setAdding(false);
                onChange([...choices, choice]);
              }}
              onCancel={() => setAdding(false)}
            />
          </li>
        )}
      </ul>
    </>
  );
}
