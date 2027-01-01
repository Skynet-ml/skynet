/**
 * Tells T3 the power, heat and lock of this computer. T3's own desktop app sends them on a pipe, and T3 pauses its
 * background work by them. Without this feed the pauses that the user chose never start. On a Mac this process reads
 * them. On Windows and Linux only the desktop app can, so it writes them to a file (desktop/src/main/host-power.ts).
 */
import { readFile } from "node:fs/promises";
import type { Writable } from "node:stream";
import { ask, parsePower } from "./diagnostics.ts";
import type { DesktopHostTelemetrySnapshot } from "./t3.ts";

type Known = "true" | "false" | "unknown";

export interface HostPower {
  readonly locked: Known;
  readonly onBattery: Known;
  readonly lowPowerMode: Known;
  readonly thermalState: DesktopHostTelemetrySnapshot["power"]["thermalState"];
}

/** T3 calls a value old after 150 seconds at its own intervals. */
const EVERY_MS = 30_000;
const HEAT = ["nominal", "fair", "serious", "critical"] as const;
const SCRIPT = `ObjC.import("Foundation"); ObjC.import("CoreGraphics");
const info = $.NSProcessInfo.processInfo;
const session = ObjC.deepUnwrap(ObjC.castRefToObject($.CGSessionCopyCurrentDictionary()));
JSON.stringify({ heat: Number(info.thermalState), low: Boolean(info.isLowPowerModeEnabled), locked: session ? Boolean(session.CGSSessionScreenIsLocked) : null });`;

const known = (value: boolean | null | undefined): Known => (typeof value === "boolean" ? (String(value) as Known) : "unknown");

async function thisComputer(): Promise<HostPower> {
  const [state, batteries] = await Promise.all([
    ask("/usr/bin/osascript", ["-l", "JavaScript", "-e", SCRIPT])
      .then((text) => JSON.parse(text) as { heat: number; low: boolean; locked: boolean | null })
      .catch(() => null),
    ask("/usr/bin/pmset", ["-g", "batt"]).catch(() => null),
  ]);
  return {
    locked: known(state?.locked),
    // A computer without a battery is never on battery.
    onBattery: known(batteries === null ? null : (parsePower(batteries, "")?.onBattery ?? false)),
    lowPowerMode: known(state?.low),
    thermalState: HEAT[state?.heat ?? -1] ?? "unknown",
  };
}

/** The app writes each 30 seconds. An older file is of an app that ended, so nothing may pause by it. */
const OLD_MS = 90_000;

async function appFile(file: string): Promise<HostPower> {
  const state = await readFile(file, "utf8")
    .then((text) => JSON.parse(text) as { at?: unknown; locked?: boolean; onBattery?: boolean; lowPowerMode?: boolean } | null)
    .catch(() => null);
  const now = typeof state?.at === "number" && Math.abs(Date.now() - state.at) < OLD_MS ? state : null;
  // Electron knows the heat of a Mac only.
  return { locked: known(now?.locked), onBattery: known(now?.onBattery), lowPowerMode: known(now?.lowPowerMode), thermalState: "unknown" };
}

export interface PowerReader {
  readonly source: DesktopHostTelemetrySnapshot["power"]["source"];
  readonly read: () => Promise<HostPower>;
}

/** Undefined: nothing can tell the state of this computer. */
export function powerReader(platform: NodeJS.Platform, file?: string): PowerReader | undefined {
  if (platform === "darwin") return { source: "node-macos-shell", read: thisComputer };
  return file ? { source: "electron-main", read: () => appFile(file) } : undefined;
}

/** Writes one line now and one each 30 seconds. The result stops it. */
export function sendHostPower(to: Writable, { source, read }: PowerReader): () => void {
  let sequence = 0;
  let stopped = false;
  const write = (line: object) => void to.write(`${JSON.stringify({ version: 1, ...line, electronPid: process.pid })}\n`);
  const send = async () => {
    const power = await read();
    if (stopped) return;
    const now = new Date();
    write({
      type: "desktopTelemetry",
      sequence: sequence++,
      sampledAtUnixMs: now.getTime(),
      power: { source, idle: "unknown", idleSeconds: null, suspended: false, stale: false, ...power, updatedAt: now.toISOString() },
      speedLimitPercent: null,
      electronProcesses: [],
    });
  };
  write({ type: "desktopTelemetryHello" });
  void send();
  const timer = setInterval(() => void send(), EVERY_MS);
  timer.unref();
  return () => {
    stopped = true;
    clearInterval(timer);
  };
}
