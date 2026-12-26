import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";

/** Local midnight of the date's day, or of a day `offset` days from it. */
export function dayStart(date: Date, offset = 0): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() + offset).getTime();
}

/** The heading of a day in a dated list: Today, Yesterday, else the calendar date. */
export function dayLabel(date: Date, now: Date = new Date()): string {
  const day = dayStart(date);
  if (day >= dayStart(now))
    return msg("auto.features.agent.panel.components.conversationdrawer.section_today");
  if (day >= dayStart(now, -1))
    return msg("auto.features.agent.panel.components.conversationdrawer.section_yesterday");
  return date.toLocaleDateString(getActiveIntlLocale(), {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}
