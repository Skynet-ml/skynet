import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { lowPowerReader } from "../src/main/low-power";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

it("reads the mode of the Mac again only after 30 seconds", async () => {
  const ask = vi.fn(async () => "true\n");
  const read = lowPowerReader("darwin", ask);
  expect([await read(), await read()]).toEqual([true, true]);
  expect(ask).toHaveBeenCalledTimes(1);
  ask.mockResolvedValue("false\n");
  vi.advanceTimersByTime(30_000);
  expect(await read()).toBe(false);
});

it("does not guess the mode", async () => {
  expect(await lowPowerReader("darwin", async () => "")()).toBeNull();
  expect(await lowPowerReader("darwin", () => Promise.reject(new Error("down")))()).toBeNull();
  const ask = vi.fn(async () => "true");
  expect(await lowPowerReader("win32", ask)()).toBeNull();
  expect(ask).not.toHaveBeenCalled();
});
