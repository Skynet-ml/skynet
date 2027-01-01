import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { wakesAt, type SnoozeChoice } from "./snooze-choices";

/** When a choice of today counts as the evening. */
const EVENING = "17:00";

function afterLabel(minutes: number): string {
  const [amount, unit] =
    minutes % 1440 === 0
      ? [minutes / 1440, "day" as const]
      : minutes % 60 === 0
        ? [minutes / 60, "hour" as const]
        : [minutes, "minute" as const];
  const label = new Intl.RelativeTimeFormat(getActiveIntlLocale()).format(amount, unit);
  // Hebrew adds the number in brackets after its own words for one and two.
  return label.replace(/\s\(\d+\)/, "").replace(/^./, (first) => first.toUpperCase());
}

const weekday = (choice: SnoozeChoice, now: Date) =>
  new Intl.DateTimeFormat(getActiveIntlLocale(), { weekday: "long" }).format(wakesAt(choice, now));

/** The words of one choice, such as "In 3 hours" or "Monday at 9:00 AM". */
export function choiceLabel(choice: SnoozeChoice, now: Date): string {
  if (choice.kind === "after") return afterLabel(choice.minutes);
  const day =
    choice.day === "today" || choice.day === "tomorrow"
      ? msg(`organise_chats_settings.${choice.day}`)
      : weekday(choice, now);
  const time = new Intl.DateTimeFormat(getActiveIntlLocale(), {
    hour: "numeric",
    minute: "2-digit",
  }).format(wakesAt(choice, now));
  return msg("organise_chats_settings.at", { day, time });
}

/** The short words of the Snooze menu, which shows the time of each choice beside them. */
export function choiceName(choice: SnoozeChoice): string {
  if (choice.kind === "after") return afterLabel(choice.minutes);
  if (choice.day === "today")
    return choice.time >= EVENING
      ? msg("organise_chats.snooze_evening")
      : msg("organise_chats_settings.today");
  return choice.day === "tomorrow"
    ? msg("organise_chats.snooze_tomorrow")
    : weekday(choice, new Date());
}
