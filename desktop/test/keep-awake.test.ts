import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { keepAwake } from "../src/main/keep-awake";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

function setup() {
  const state = { works: false, fails: false };
  const blocker = { start: vi.fn(() => 0), stop: vi.fn() };
  const working = async () => {
    if (state.fails) throw new Error("down");
    return state.works;
  };
  return { state, blocker, stop: keepAwake({ working, blocker }) };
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
