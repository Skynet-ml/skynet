export const WEEKDAYS = [
  "sunday",
  "monday",
  "tuesday",
  "wednesday",
  "thursday",
  "friday",
  "saturday",
] as const;
export type SnoozeDay = "today" | "tomorrow" | (typeof WEEKDAYS)[number];

/** One choice of the Snooze menu: after some minutes, or at a time of a day. */
export type SnoozeChoice =
  | { kind: "after"; minutes: number }
  /** `time` is "HH:MM". A weekday is the next one after today. */
  | { kind: "at"; day: SnoozeDay; time: string };

export const MAX_SNOOZE_CHOICES = 8;
export const MAX_SNOOZE_MINUTES = 30 * 24 * 60;

/** When a chat that the user snoozes now comes back. */
export function wakesAt(choice: SnoozeChoice, now: Date): Date {
  if (choice.kind === "after") return new Date(now.getTime() + choice.minutes * 60_000);
  const { day, time } = choice;
  const [hours = 0, minutes = 0] = time.split(":").map(Number);
  const ahead =
    day === "today"
      ? 0
      : day === "tomorrow"
        ? 1
        : (WEEKDAYS.indexOf(day) - now.getDay() + 7) % 7 || 7;
  return new Date(now.getFullYear(), now.getMonth(), now.getDate() + ahead, hours, minutes);
}

/** The choices with the soonest first. One that is over for today goes last, and the menu leaves it out. */
export function sortSnoozeChoices(choices: readonly SnoozeChoice[], now: Date) {
  return choices
    .map((choice) => {
      const at = wakesAt(choice, now);
      return { choice, at, passed: at <= now };
    })
    .sort((a, b) => Number(a.passed) - Number(b.passed) || a.at.getTime() - b.at.getTime());
}

const key = (choice: SnoozeChoice) =>
  choice.kind === "after" ? `${choice.minutes}` : `${choice.day} ${choice.time}`;

export const sameChoice = (a: SnoozeChoice, b: SnoozeChoice) => key(a) === key(b);

/** The choices of the Snooze menu now: none that is over for today, and one for each time. */
export function snoozeMenu(choices: readonly SnoozeChoice[], now: Date) {
  return sortSnoozeChoices(choices, now).filter(
    ({ at, passed }, index, all) => !passed && at.getTime() !== all[index - 1]?.at.getTime(),
  );
}
