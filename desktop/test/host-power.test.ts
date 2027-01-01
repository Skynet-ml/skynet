import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { reportHostPower } from "../src/main/host-power";

let dir: string;
beforeEach(() => {
  vi.useFakeTimers();
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-power-"));
});
afterEach(() => {
  vi.useRealTimers();
  fs.rmSync(dir, { recursive: true, force: true });
});

function computer() {
  const state = { idle: "active" as "active" | "idle" | "locked" | "unknown", battery: false, log: vi.fn() };
  const monitor = Object.assign(new EventEmitter(), { getSystemIdleState: () => state.idle, isOnBatteryPower: () => state.battery });
  const report = (lowPower: () => Promise<boolean | null> = async () => null) => reportHostPower({ dir, monitor: monitor as never, lowPower, log: state.log });
  const file = path.join(dir, "host-power.json");
  const written = () => JSON.parse(fs.readFileSync(file, "utf8")) as Record<string, unknown>;
  return { state, monitor, report, file, written };
}
const settle = () => vi.advanceTimersByTimeAsync(0);

it("writes the state now, each 30 seconds and at a change, until the stop", async () => {
  const { state, monitor, report, file, written } = computer();
  const stop = report(async () => true);
  await settle();
  expect(written()).toEqual({ at: Date.now(), locked: false, onBattery: false, lowPowerMode: true });
  if (process.platform !== "win32") expect(fs.statSync(file).mode & 0o777).toBe(0o600);
  state.battery = true;
  monitor.emit("on-battery");
  await settle();
  expect(written().onBattery).toBe(true);
  state.idle = "locked";
  await vi.advanceTimersByTimeAsync(30_000);
  expect(written()).toMatchObject({ at: Date.now(), locked: true });
  stop();
  expect(fs.readdirSync(dir)).toEqual([]);
  monitor.emit("on-ac");
  await vi.advanceTimersByTimeAsync(60_000);
  expect(fs.readdirSync(dir)).toEqual([]);
});

it("believes the lock event before the system does, and keeps the lock when the system does not know it", async () => {
  const { state, monitor, report, written } = computer();
  const stop = report();
  await settle();
  monitor.emit("lock-screen");
  // A second event before the write does not lose the lock.
  monitor.emit("on-battery");
  await settle();
  expect(written().locked).toBe(true);
  state.idle = "unknown";
  await vi.advanceTimersByTimeAsync(30_000);
  expect(written().locked).toBe(true);
  state.idle = "idle";
  await vi.advanceTimersByTimeAsync(30_000);
  expect(written().locked).toBe(false);
  stop();
});

it("keeps the newest state when two answers come in the wrong order, and writes nothing after the stop", async () => {
  const { monitor, report, file, written } = computer();
  const answers: Array<(mode: boolean) => void> = [];
  const stop = report(() => new Promise((resolve) => answers.push(resolve)));
  monitor.emit("resume");
  answers[1]!(true);
  await settle();
  answers[0]!(false);
  await settle();
  expect(written().lowPowerMode).toBe(true);
  monitor.emit("resume");
  stop();
  answers[2]!(false);
  await settle();
  expect(fs.existsSync(file)).toBe(false);
});

it("goes on after a write that fails", async () => {
  const { state, report, file, written } = computer();
  fs.mkdirSync(path.join(file, "busy"), { recursive: true });
  const stop = report();
  await settle();
  expect(state.log).toHaveBeenCalledOnce();
  fs.rmSync(file, { recursive: true });
  await vi.advanceTimersByTimeAsync(30_000);
  expect(written().locked).toBe(false);
  stop();
});
