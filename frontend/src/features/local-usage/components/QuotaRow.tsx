import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { limitPercent } from "@/shared/lib/usage-limit";
import { ProgressBar } from "@/shared/ui/progress-bar";
import {
  formatPercent,
  formatReset,
  type CliModelLimit,
  type CliQuotaWindow,
} from "../lib/cli-usage";

const LIMIT_KEYS: Partial<Record<string, MessageKey>> = {
  "Monthly spend": "localUsage.limit.monthly_spend",
  "Monthly credit limit": "localUsage.limit.monthly_credits",
  "Monthly chat": "localUsage.limit.monthly_chat",
};

const GROUP_LIMIT_KEYS = {
  session: "localUsage.limit.session",
  weekly: "localUsage.limit.weekly",
  monthly: "localUsage.limit.monthly",
} as const satisfies Record<string, MessageKey>;

/** Translate the words of a limit's name; model names, such as "Opus", stay as they are. */
export function limitLabel(name: string): string {
  const key = LIMIT_KEYS[name];
  if (key) return msg(key);
  const [, group, window] = /^(.+) (session|weekly|monthly)$/.exec(name) ?? [];
  if (!group) return name;
  return msg(GROUP_LIMIT_KEYS[window as keyof typeof GROUP_LIMIT_KEYS], { name: group });
}

/** One limit as a bar: its name and reset time, the bar, and the percent used. */
export function QuotaRow({
  label,
  quota,
  locale,
}: {
  label: string;
  quota: CliModelLimit | CliQuotaWindow;
  locale: string;
}) {
  const { usageLimitsAs } = useDevicePrefs();
  const percent = limitPercent(quota.used_percent, usageLimitsAs);
  const resets = quota.resets_at ? formatReset(quota.resets_at, locale) : null;
  const tone =
    quota.used_percent >= 100 ? "danger" : quota.used_percent >= 80 ? "warning" : "primary";
  return (
    <div className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-x-4 gap-y-1">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium">{label}</p>
        {resets && (
          <p className="text-xs text-muted-foreground">
            {msg("localUsage.resets", { time: resets })}
          </p>
        )}
      </div>
      <ProgressBar value={percent} tone={tone} aria-label={label} />
      <span className="text-sm tabular-nums text-muted-foreground">
        {msg(usageLimitsAs === "left" ? "localUsage.left" : "localUsage.used", {
          percent: formatPercent(percent, locale),
        })}
      </span>
    </div>
  );
}
