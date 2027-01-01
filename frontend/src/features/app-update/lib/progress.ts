import { formatTimeLeft } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import type { UpdateProgress } from "../types";

/** The share of the download that arrived, from 0 to 1, or null when the size is unknown. */
function updateFraction(progress: UpdateProgress | null): number | null {
  if (!progress?.total) return null;
  return Math.max(0, Math.min(1, progress.received / progress.total));
}

// 1 MB is 1,000,000 bytes, the same unit as the CLI update tooltip.
function formatMegabytes(bytes: number, locale: string): string {
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit: "megabyte",
    maximumFractionDigits: 0,
  }).format(bytes / 1_000_000);
}

/** The tooltip while the update downloads, for example "Downloading update: 12 MB of 40 MB (30%) · about 2 min left". */
export function updateProgressLabel(
  progress: UpdateProgress | null,
  locale: string,
): string | null {
  const fraction = updateFraction(progress);
  if (progress?.total == null || fraction === null) return null;
  const params = {
    done: formatMegabytes(progress.received, locale),
    total: formatMegabytes(progress.total, locale),
    percent: new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 }).format(
      fraction,
    ),
  };
  // At 100% Squirrel still unpacks and checks the bundle, so a time left would be wrong.
  if (progress.secondsLeft === null || fraction >= 1) return msg("app.update.progress", params);
  return msg("app.update.progress_time", {
    ...params,
    time: formatTimeLeft(progress.secondsLeft, locale),
  });
}
