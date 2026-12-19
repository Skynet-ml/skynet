/**
 * Number and time formats of the local token usage page.
 *
 * Ported from T3 Code's usage page (packages/shared/src/usageFormat.ts and
 * usageLimitsCopy.ts), MIT License, Copyright (c) T3 Tools Inc. The rules
 * match T3 Code; the locale comes from the caller.
 */

const TOKEN_SUFFIXES = ["K", "M", "B", "T"] as const;

const formatters = new Map<string, Intl.NumberFormat>();

/** One cached Intl.NumberFormat per locale and option set. */
function numberFormat(locale: string, options: Intl.NumberFormatOptions): Intl.NumberFormat {
  const key = `${locale}:${JSON.stringify(options)}`;
  let formatter = formatters.get(key);
  if (formatter === undefined) {
    formatter = new Intl.NumberFormat(locale, options);
    formatters.set(key, formatter);
  }
  return formatter;
}

/** Round a scaled token count: no decimals from 100, one from 10, else two; a whole value drops its ".0". */
function roundScaled(value: number): { fixed: string; digits: number } {
  const abs = Math.abs(value);
  const digits = abs >= 100 ? 0 : abs >= 10 ? 1 : 2;
  return { fixed: value.toFixed(digits).replace(/\.0+$/, ""), digits };
}

/** The rounded scaled count in the locale's digits, with no grouping. */
function trimScaled(value: number, locale: string): string {
  const { fixed, digits } = roundScaled(value);
  const shown = fixed.includes(".") ? digits : 0;
  return numberFormat(locale, {
    minimumFractionDigits: shown,
    maximumFractionDigits: shown,
    useGrouping: false,
  }).format(Number(fixed));
}

/** A token count, short: 950, 45.6K, 1.23M. The unit is picked after rounding, so 999,999 reads 1M. */
export function formatTokens(value: number, locale = "en-US"): string {
  if (Math.abs(Math.round(value)) < 1e3) return numberFormat(locale, {}).format(Math.round(value));
  let scaled = value / 1e3;
  let unit = 0;
  while (Math.abs(Number(roundScaled(scaled).fixed)) >= 1e3 && unit < TOKEN_SUFFIXES.length - 1) {
    scaled /= 1e3;
    unit += 1;
  }
  return `${trimScaled(scaled, locale)}${TOKEN_SUFFIXES[unit]}`;
}

/** US dollars, always with cents. */
export function formatUsd(value: number, locale = "en-US"): string {
  return numberFormat(locale, {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value);
}

/**
 * A share (0 to 1) as a percent with one decimal. A nonzero share never reads 0%, and a
 * share short of the whole never reads 100%.
 */
export function formatPercent(share: number, locale = "en-US", digits = 1): string {
  const format = (percent: number) =>
    numberFormat(locale, {
      style: "percent",
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    }).format(Number(percent.toFixed(digits)) / 100);
  const percent = share * 100;
  const smallest = 10 ** -digits;
  if (percent > 0 && percent < smallest) return `<${format(smallest)}`;
  const largest = 100 - smallest;
  if (percent < 100 && percent > largest) return `>${format(largest)}`;
  return format(percent);
}

/** A calendar day ("2026-12-05") as a short month and day, read in UTC so the day never shifts. */
export function formatDayShort(day: string, locale = "en-US"): string {
  const [year, month, date] = day.split("-").map(Number);
  if (!year || !month || !date) return day;
  return new Intl.DateTimeFormat(locale, {
    timeZone: "UTC",
    month: "short",
    day: "numeric",
  }).format(new Date(Date.UTC(year, month - 1, date)));
}

/** The hour that an ISO time starts, in the user's zone. */
export function formatHourShort(iso: string, timeZone: string, locale = "en-US"): string {
  const time = Date.parse(iso);
  if (Number.isNaN(time)) return iso;
  return new Intl.DateTimeFormat(locale, { timeZone, hour: "numeric" }).format(new Date(time));
}
