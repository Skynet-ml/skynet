"use client";

import { useState } from "react";

import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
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
  wakesAt,
  type SnoozeChoice,
} from "../snooze-choices";
import { SnoozeChoiceForm } from "./SnoozeChoiceForm";


/** The words of one choice, such as "In 3 hours" or "Monday at 9:00 AM". */
function choiceLabel(choice: SnoozeChoice, now: Date): string {
  const locale = getActiveIntlLocale();
  if (choice.kind === "after") {
    const { minutes } = choice;
    const [amount, unit] =
      minutes % 1440 === 0
        ? [minutes / 1440, "day" as const]
        : minutes % 60 === 0
          ? [minutes / 60, "hour" as const]
          : [minutes, "minute" as const];
    const label = new Intl.RelativeTimeFormat(locale).format(amount, unit);
    // Hebrew adds the number in brackets after its own words for one and two.
    return label.replace(/\s\(\d+\)/, "").replace(/^./, (first) => first.toUpperCase());
  }
  const at = wakesAt(choice, now);
  const day =
    choice.day === "today" || choice.day === "tomorrow"
      ? msg(`organise_chats_settings.${choice.day}`)
      : new Intl.DateTimeFormat(locale, { weekday: "long" }).format(at);
  const time = new Intl.DateTimeFormat(locale, { hour: "numeric", minute: "2-digit" }).format(at);
  return msg("organise_chats_settings.at", { day, time });
}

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
