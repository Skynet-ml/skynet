"use client";

import { useId, useState } from "react";
import { msg } from "@/shared/lib/messages";
import { AppDatePicker, toISODate } from "@/shared/ui/app-date-picker";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { TimePicker } from "@/shared/ui/schedule/time-picker";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

const HOUR_MS = 3_600_000;

function Actions({ save, disabled, onCancel }: { save: string; disabled: boolean; onCancel: () => void }) {
  return (
    <DialogFooter>
      <Button type="button" variant="ghost" onClick={onCancel}>
        {msg("organise_chats.cancel")}
      </Button>
      <Button type="submit" disabled={disabled}>
        {save}
      </Button>
    </DialogFooter>
  );
}

/** Ask for the name of a new group or tag. Mount it to open it. */
export function NameDialog({
  title,
  maxLength,
  onSave,
  onClose,
}: {
  title: string;
  maxLength: number;
  onSave: (name: string) => void;
  onClose: () => void;
}) {
  const id = useId();
  const [name, setName] = useState("");
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-sm" aria-describedby={undefined}>
        <DialogTitleRow title={title} />
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            onSave(name.trim());
            onClose();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={id} className="text-xs">
              {msg("organise_chats.name")}
            </Label>
            <Input
              id={id}
              dir="auto"
              autoFocus
              autoComplete="off"
              maxLength={maxLength}
              value={name}
              onChange={(event) => setName(event.target.value)}
              className={TOUCH_FIELD_SM}
            />
          </div>
          <Actions save={msg("organise_chats.create")} disabled={!name.trim()} onCancel={onClose} />
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Ask for the date and time when a snoozed chat comes back. Mount it to open it. */
export function WakeTimeDialog({
  onSave,
  onClose,
}: {
  onSave: (until: string) => void;
  onClose: () => void;
}) {
  const id = useId();
  const [start] = useState(() => new Date(Date.now() + HOUR_MS));
  const [date, setDate] = useState(toISODate(start));
  const [time, setTime] = useState(start.toTimeString().slice(0, 5));
  const [past, setPast] = useState(false);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-sm" aria-describedby={undefined}>
        <DialogTitleRow title={msg("organise_chats.wake_title")} />
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            const at = new Date(`${date}T${time}`);
            if (at.getTime() <= Date.now()) return setPast(true);
            onSave(at.toISOString());
            onClose();
          }}
        >
          <div className="grid grid-cols-2 gap-3">
            <div className="flex flex-col gap-1.5">
              <span aria-hidden className="text-xs font-medium">
                {msg("organise_chats.wake_date")}
              </span>
              <AppDatePicker
                value={date}
                min={toISODate(new Date())}
                ariaLabel={msg("organise_chats.wake_date")}
                onChange={(next) => {
                  if (next) setDate(next);
                  setPast(false);
                }}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={id} className="text-xs">
                {msg("organise_chats.wake_time")}
              </Label>
              <TimePicker
                id={id}
                value={time}
                onChange={(next) => {
                  setTime(next);
                  setPast(false);
                }}
              />
            </div>
          </div>
          {past && (
            <p role="alert" className="text-xs text-destructive">
              {msg("organise_chats.wake_past")}
            </p>
          )}
          <Actions save={msg("organise_chats.wake_save")} disabled={false} onCancel={onClose} />
        </form>
      </DialogContent>
    </Dialog>
  );
}
