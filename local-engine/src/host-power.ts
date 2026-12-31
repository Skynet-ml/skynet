/**
 * Tells T3 the power, heat and lock of this computer. T3's own desktop app sends them on a pipe, and T3 pauses its
 * background work by them. Without this feed the pauses that the user chose never start.
 */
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

/** Writes one line now and one each 30 seconds. The result stops it. */
export function sendHostPower(to: Writable, read: () => Promise<HostPower> = thisComputer): () => void {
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
      power: { source: "node-macos-shell", idle: "unknown", idleSeconds: null, suspended: false, stale: false, ...power, updatedAt: now.toISOString() },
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
