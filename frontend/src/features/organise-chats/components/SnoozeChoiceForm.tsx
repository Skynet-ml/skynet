"use client";

import { useState } from "react";

import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { NumberInput } from "@/shared/ui/number-input";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Segmented } from "@/shared/ui/segmented";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { MAX_SNOOZE_MINUTES, WEEKDAYS, type SnoozeChoice, type SnoozeDay } from "../snooze-choices";


const UNIT_MINUTES = { minute: 1, hour: 60, day: 1440 };
type Unit = keyof typeof UNIT_MINUTES;
const UNITS: Unit[] = ["minute", "hour", "day"];
const DAYS: SnoozeDay[] = ["today", "tomorrow", ...WEEKDAYS];

/** The word of a day. Any Sunday starts the week of names. */
const dayLabel = (day: SnoozeDay) =>
  day === "today" || day === "tomorrow"
    ? msg(`organise_chats_settings.${day}`)
    : new Intl.DateTimeFormat(getActiveIntlLocale(), { weekday: "long" }).format(
        new Date(2026, 0, 4 + WEEKDAYS.indexOf(day)),
      );

function Pick<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: Array<{ value: T; label: string }>;
  onChange: (value: T) => void;
}) {
  return (
    <Select value={value} onValueChange={(next) => onChange(next as T)}>
      <SelectTrigger
        size="sm"
        aria-label={label}
        className={cn(TOUCH_FIELD_SM, "w-auto")}
        widthFor={options.map((option) => option.label)}
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** Adds one choice: after some time, or at a time of a day. */
export function SnoozeChoiceForm({
  isTaken,
  onAdd,
  onCancel,
}: {
  isTaken: (choice: SnoozeChoice) => boolean;
  onAdd: (choice: SnoozeChoice) => void;
  onCancel: () => void;
}) {
  const [kind, setKind] = useState<SnoozeChoice["kind"]>("after");
  const [amount, setAmount] = useState(30);
  const [unit, setUnit] = useState<Unit>("minute");
  const [day, setDay] = useState<SnoozeDay>("tomorrow");
  const [time, setTime] = useState("14:00");
  const max = MAX_SNOOZE_MINUTES / UNIT_MINUTES[unit];
  const choice: SnoozeChoice =
    kind === "after" ? { kind, minutes: amount * UNIT_MINUTES[unit] } : { kind, day, time };
  const taken = isTaken(choice);
  return (
    <form
      className="flex flex-col gap-3 pt-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (!taken) onAdd(choice);
      }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Segmented
          size="sm"
          label={msg("organise_chats_settings.add")}
          value={kind}
          onChange={setKind}
          options={[
            { value: "after", label: msg("organise_chats_settings.kind_after") },
            { value: "at", label: msg("organise_chats_settings.kind_at") },
          ]}
        />
        {kind === "after" ? (
          <>
            <NumberInput
              size="sm"
              className="w-28"
              min={1}
              max={max}
              value={amount}
              aria-label={msg("organise_chats_settings.amount")}
              onChange={setAmount}
            />
            <Pick
              label={msg("organise_chats_settings.unit")}
              value={unit}
              options={UNITS.map((value) => ({ value, label: msg(`organise_chats_settings.${value}`) }))}
              onChange={(next) => {
                setUnit(next);
                setAmount(Math.min(amount, MAX_SNOOZE_MINUTES / UNIT_MINUTES[next]));
              }}
            />
          </>
        ) : (
          <>
            <Pick
              label={msg("organise_chats_settings.which_day")}
              value={day}
              options={DAYS.map((value) => ({ value, label: dayLabel(value) }))}
              onChange={setDay}
            />
            <Input
              type="time"
              required
              aria-label={msg("organise_chats_settings.time")}
              className={cn(TOUCH_FIELD_SM, "w-32")}
              value={time}
              onChange={(event) => setTime(event.target.value)}
            />
          </>
        )}
      </div>
      {taken && (
        <p role="alert" className="text-xs text-[var(--danger)]">
          {msg("organise_chats_settings.duplicate")}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={taken}>
          {msg("organise_chats_settings.save")}
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
          {msg("organise_chats_settings.cancel")}
        </Button>
      </div>
    </form>
  );
}
