/** One installed CLI against its newest release. */
export interface CliUpdate {
  /** The host provider's id, as in the provider registry. */
  id: string;
  current: string | null;
  latest: string | null;
  /** `unknown` when the installed or the newest version could not be read. */
  status: "available" | "current" | "unknown";
  /** Skynet can run the update itself. */
  automatic: boolean;
  /** The command for the user when Skynet cannot run it; null when that is not known either. */
  manual: string | null;
}

/** How one update goes or ended. */
export interface CliUpdateProgress {
  status: "idle" | "running" | "updated" | "unchanged" | "timeout" | "error" | "busy";
  bytes: number | null;
  total: number | null;
  version: string | null;
  reason: string | null;
}

// The limit readers and the local logs have their own names for some host providers.
const PROVIDER_IDS: Record<string, string> = {
  claude: "claude-code",
  codex: "codex-cli",
  droid: "acp:factory-droid",
  // The Cursor agent is Grok Build.
  grok: "acp:cursor",
};

/** The host provider id of a Usage tab. */
export function updateId(tab: string): string {
  return PROVIDER_IDS[tab] ?? tab;
}

/** The downloaded part of an update in 0 to 1, or null when the size or the count is unknown. */
export function updateFraction(progress: CliUpdateProgress): number | null {
  if (progress.bytes === null || !progress.total) return null;
  return Math.max(0, Math.min(1, progress.bytes / progress.total));
}

/** Format a download size in megabytes, like the Finder does (1 MB = 1,000,000 bytes). */
export function formatMegabytes(bytes: number, locale: string): string {
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit: "megabyte",
    maximumFractionDigits: 0,
  }).format(bytes / 1_000_000);
}
