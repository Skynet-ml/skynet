import fs from "node:fs";
import path from "node:path";
import type { PowerMonitor } from "electron";

/** The chat engine reads this file (local-engine/src/host-power.ts) and calls a value of 90 seconds ago old. */
const POWER_FILE = "host-power.json";
const EVERY_MS = 30_000;
const IDLE_SECONDS = 60;

/**
 * Write the lock and the power of a Windows or Linux computer for the chat
 * engine, now, each 30 seconds and at each change. T3's own desktop app sends
 * the same values of Electron. On a Mac the engine reads them without the app.
 *
 * Args:
 *   options.dir: The folder of the local state; the backend names the file there.
 *   options.monitor: Electron's powerMonitor.
 *   options.lowPower: Reads the Low Power Mode; null when it is not known.
 *
 * Returns:
 *   Stops the reports and removes the file.
 */
export function reportHostPower({ dir, monitor, lowPower, log }: {
  dir: string;
  monitor: Pick<PowerMonitor, "on" | "off" | "getSystemIdleState" | "isOnBatteryPower">;
  lowPower: () => Promise<boolean | null>;
  log: (line: string) => void;
}): () => void {
  const file = path.join(dir, POWER_FILE);
  let locked: boolean | null = null;
  // The system can still give the old lock state just after the event.
  let lockIsNew = false;
  let latest = 0;
  const report = async () => {
    const turn = ++latest;
    const lowPowerMode = await lowPower();
    // A later report, or the stop, makes this one old.
    if (turn !== latest) return;
    const state = lockIsNew ? "unknown" : monitor.getSystemIdleState(IDLE_SECONDS);
    if (state !== "unknown") locked = state === "locked";
    lockIsNew = false;
    try {
      fs.writeFileSync(`${file}.tmp`, JSON.stringify({ at: Date.now(), locked, onBattery: monitor.isOnBatteryPower(), lowPowerMode }), { mode: 0o600 });
      fs.renameSync(`${file}.tmp`, file);
    } catch (err) {
      // The next report comes in 30 seconds. Windows refuses a change while the engine reads the file.
      log(`power report failed: ${(err as Error).message}`);
    }
  };
  const changed = () => void report();
  const lock = (value: boolean) => () => {
    locked = value;
    lockIsNew = true;
    changed();
  };
  const events = { "lock-screen": lock(true), "unlock-screen": lock(false), resume: changed, "on-battery": changed, "on-ac": changed };
  const names = Object.keys(events) as Array<keyof typeof events>;
  // The types of Electron have one signature for each event.
  for (const name of names) monitor.on(name as "resume", events[name]);
  changed();
  const timer = setInterval(changed, EVERY_MS);
  return () => {
    latest += 1;
    clearInterval(timer);
    for (const name of names) monitor.off(name as "resume", events[name]);
    for (const old of [file, `${file}.tmp`]) fs.rmSync(old, { force: true });
  };
}
