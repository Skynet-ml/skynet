import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { keepAwake } from "../src/main/keep-awake";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

function setup() {
  const state = { works: false, fails: false, allowed: true, unknown: false };
  const blocker = { start: vi.fn(() => 0), stop: vi.fn() };
  const working = async () => {
    if (state.fails) throw new Error("down");
    return state.works;
  };
  const allowed = async () => {
    if (state.unknown) throw new Error("down");
    return state.allowed;
  };
  return { state, blocker, stop: keepAwake({ working, allowed, blocker }) };
}

it("holds once while an agent works, and releases about 60 s after the work", async () => {
  const { state, blocker, stop } = setup();
  await vi.advanceTimersByTimeAsync(30_000);
  expect(blocker.start).not.toHaveBeenCalled();
  state.works = true;
  await vi.advanceTimersByTimeAsync(45_000);
  expect(blocker.start).toHaveBeenCalledExactlyOnceWith("prevent-app-suspension");
  state.works = false;
  await vi.advanceTimersByTimeAsync(45_000);
  expect(blocker.stop).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(30_000);
  expect(blocker.stop).toHaveBeenCalledExactlyOnceWith(0);
  stop();
});

it("keeps the same hold when the next turn starts within the 60 s", async () => {
  const { state, blocker, stop } = setup();
  state.works = true;
  await vi.advanceTimersByTimeAsync(15_000);
  state.works = false;
  await vi.advanceTimersByTimeAsync(30_000);
  state.works = true;
  await vi.advanceTimersByTimeAsync(90_000);
  expect(blocker.start).toHaveBeenCalledOnce();
  expect(blocker.stop).not.toHaveBeenCalled();
  stop();
  expect(blocker.stop).toHaveBeenCalledOnce();
});

it("lets the computer sleep when the backend does not answer", async () => {
  const { state, blocker, stop } = setup();
  state.works = true;
  await vi.advanceTimersByTimeAsync(15_000);
  state.fails = true;
  await vi.advanceTimersByTimeAsync(90_000);
  expect(blocker.stop).toHaveBeenCalledOnce();
  stop();
});

it("releases at the next check when the user turns the switch off, and holds nothing while it is off", async () => {
  const { state, blocker, stop } = setup();
  state.works = true;
  await vi.advanceTimersByTimeAsync(15_000);
  expect(blocker.start).toHaveBeenCalledOnce();
  state.allowed = false;
  await vi.advanceTimersByTimeAsync(15_000);
  expect(blocker.stop).toHaveBeenCalledOnce();
  await vi.advanceTimersByTimeAsync(90_000);
  expect(blocker.start).toHaveBeenCalledOnce();
  state.allowed = true;
  await vi.advanceTimersByTimeAsync(15_000);
  expect(blocker.start).toHaveBeenCalledTimes(2);
  stop();
});

it("holds when the switch cannot be read, as its default is on", async () => {
  const { state, blocker, stop } = setup();
  state.works = true;
  state.unknown = true;
  await vi.advanceTimersByTimeAsync(15_000);
  expect(blocker.start).toHaveBeenCalledOnce();
  stop();
});
