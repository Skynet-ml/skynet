import { FunnelX, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { getStatusLabel } from "@/shared/constants/job-status";
import { modelDisplayName } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import type { UseAnalyticsFiltersReturn } from "../hooks/use-analytics-filters";

const DATE_FORMAT: Intl.DateTimeFormatOptions = { day: "numeric", month: "short", year: "numeric" };

/**
 * Label the date filter's chip, as the range picker shows the same days.
 *
 * A bare ISO day parses as UTC midnight, which is the day before west of UTC,
 * so each day is read as local midnight.
 */
export function filterDateLabel(date: string | null, dateTo: string | null, locale: string): string {
  const day = (iso: string) => new Date(`${iso}T00:00:00`);
  if (date) {
    return dateTo && dateTo !== date
      ? new Intl.DateTimeFormat(locale, DATE_FORMAT).formatRange(day(date), day(dateTo))
      : day(date).toLocaleDateString(locale, DATE_FORMAT);
  }
  return dateTo ? `… – ${day(dateTo).toLocaleDateString(locale, DATE_FORMAT)}` : "";
}

export function AnalyticsFilterChips({
  filters,
  sessionUser,
}: {
  filters: UseAnalyticsFiltersReturn;
  sessionUser: string;
}) {
  const {
    range,
    optimizer,
    model,
    status,
    date,
    dateTo,
    owner,
    access,
    improvement,
    runtime,
    setRange,
    setOptimizer,
    setModel,
    setStatus,
    setDate,
    setOwner,
    setAccess,
    setImprovement,
    setRuntime,
    hasFilters,
    clearAll,
  } = filters;
  if (!hasFilters) return null;

  const dateLabel = filterDateLabel(date, dateTo, getActiveIntlLocale());
  const bucketClearLabel = msg("auto.features.dashboard.components.analyticstab.literal.2");
  const clearAllLabel = msg("auto.features.dashboard.components.analyticstab.3");

  const ownerIsMe = Boolean(owner) && owner!.toLowerCase() === sessionUser.toLowerCase();
  const accessLabels: Record<string, string> = {
    mine: msg("dashboard.role.mine"),
    owner: msg("dashboard.role_short.owner"),
    editor: msg("dashboard.role_short.editor"),
    viewer: msg("dashboard.role_short.viewer"),
  };

  return (
    <div className="flex items-center gap-2 flex-wrap">
      {access && (
        <FilterChip
          label={accessLabels[access] ?? access}
          ariaLabel={msg("dashboard.analytics.access_filter_clear")}
          onClear={() => setAccess(null)}
        />
      )}
      {owner && (
        <FilterChip
          dir={ownerIsMe ? undefined : "ltr"}
          label={ownerIsMe ? msg("dashboard.owner.me") : owner}
          title={owner}
          truncate={!ownerIsMe}
          ariaLabel={msg("dashboard.analytics.owner_filter_clear")}
          onClear={() => setOwner(null)}
        />
      )}
      {range !== "all" && (
        <FilterChip
          label={msg(`usage.range.${range}`)}
          ariaLabel={msg("dashboard.analytics.range_filter_clear")}
          onClear={() => setRange("all")}
        />
      )}
      {optimizer !== "all" && (
        <FilterChip
          dir="ltr"
          label={optimizer}
          ariaLabel={msg("dashboard.analytics.optimizer_filter_clear")}
          onClear={() => setOptimizer("all")}
        />
      )}
      {(date || dateTo) && (
        <FilterChip label={dateLabel} ariaLabel={bucketClearLabel} onClear={() => setDate(null)} />
      )}
      {improvement && (
        <FilterChip
          dir="ltr"
          label={`${improvement.label} ${msg("dashboard.analytics.axis_points")}`}
          ariaLabel={bucketClearLabel}
          onClear={() => setImprovement(null)}
        />
      )}
      {runtime && (
        <FilterChip
          dir="ltr"
          label={`${runtime.label} ${msg("dashboard.analytics.axis_minutes")}`}
          ariaLabel={bucketClearLabel}
          onClear={() => setRuntime(null)}
        />
      )}
      {model !== "all" && (
        <FilterChip
          dir="ltr"
          label={modelDisplayName(model)}
          title={model}
          truncate
          ariaLabel={msg("auto.features.dashboard.components.analyticstab.literal.4")}
          onClear={() => setModel("all")}
        />
      )}
      {status !== "all" && (
        <FilterChip
          label={getStatusLabel(status)}
          ariaLabel={msg("auto.features.dashboard.components.analyticstab.literal.5")}
          onClear={() => setStatus("all")}
        />
      )}
      <TooltipButton tooltip={clearAllLabel}>
        <Button
          variant="ghost"
          size="icon-sm"
          type="button"
          onClick={clearAll}
          className="ms-0.5"
          aria-label={clearAllLabel}
        >
          <FunnelX className="size-4" aria-hidden="true" />
        </Button>
      </TooltipButton>
    </div>
  );
}

function FilterChip({
  label,
  ariaLabel,
  onClear,
  dir,
  title,
  truncate,
}: {
  label: string;
  ariaLabel: string;
  onClear: () => void;
  dir?: "ltr" | "rtl";
  title?: string;
  truncate?: boolean;
}) {
  return (
    <span className="group inline-flex items-center gap-1.5 rounded-lg border border-border bg-card pe-1 ps-2.5 py-1 transition-all duration-150 hover:bg-accent">
      <span
        className={`text-[0.6875rem] font-medium text-foreground/80 ${truncate ? "font-mono truncate max-w-[140px]" : ""}`}
        dir={dir}
        title={title}
      >
        {label}
      </span>
      <TooltipButton tooltip={ariaLabel}>
        <button
          type="button"
          onClick={onClear}
          className="close-button hover:text-primary [--close-btn-size:20px] [--close-btn-radius:6px] [--close-btn-icon:12px]"
          aria-label={ariaLabel}
        >
          <X />
        </button>
      </TooltipButton>
    </span>
  );
}
