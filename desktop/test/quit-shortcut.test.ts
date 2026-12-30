import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { type KeyInput, QUIT_DOUBLE_PRESS_MS, QUIT_HOLD_DURATION_MS, type QuitHint, type QuitMode, quitShortcut } from "../src/main/quit-shortcut";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

function harness(mode: QuitMode = "hold", platform: NodeJS.Platform = "darwin") {
  const hints: QuitHint[] = [];
  const conceal = vi.fn();
  const quit = vi.fn();
  const preventDefault = vi.fn();
  const handler = quitShortcut({ platform, mode: () => mode, notify: (hint) => hints.push(hint), conceal, quit });
  const send = (change: Partial<KeyInput> = {}) =>
    handler(
      { preventDefault },
      { type: "keyDown", key: "q", code: "KeyQ", meta: platform === "darwin", control: platform !== "darwin", alt: false, shift: false, isAutoRepeat: false, ...change },
    );
  const press = () => {
    send();
    send({ type: "keyUp" });
  };
  const hold = (ms: number, every = 100) => {
    send();
    for (let at = 0; at < ms; at += every) {
      vi.advanceTimersByTime(every);
      send({ isAutoRepeat: true });
    }
  };
  return { hints, conceal, quit, preventDefault, send, press, hold };
}

it("quits after a full hold, when the key goes up", () => {
  const { hints, conceal, quit, send, hold } = harness();
  hold(QUIT_HOLD_DURATION_MS);
  expect(conceal).toHaveBeenCalledOnce();
  expect(quit).not.toHaveBeenCalled();
  send({ type: "keyUp" });
  vi.runAllTimers();
  expect(quit).toHaveBeenCalledOnce();
  expect(hints).toEqual([{ state: "down", mode: "hold" }, { state: "up" }]);
});

it("quits after a full hold when macOS does not send the release", () => {
  const { quit, hold } = harness();
  hold(QUIT_HOLD_DURATION_MS, 400);
  vi.advanceTimersByTime(700);
  expect(quit).not.toHaveBeenCalled();
  vi.advanceTimersByTime(200);
  expect(quit).toHaveBeenCalledOnce();
});

it("does not quit after one short press, and takes the hint away", () => {
  const released = harness();
  released.press();
  vi.runAllTimers();
  expect(released.quit).not.toHaveBeenCalled();
  expect(released.hints).toEqual([{ state: "down", mode: "hold" }, { state: "up" }]);

  const dropped = harness();
  dropped.send();
  vi.runAllTimers();
  expect(dropped.quit).not.toHaveBeenCalled();
  expect(dropped.hints.at(-1)).toEqual({ state: "up" });
});

it.each(["hold", "double-click"] as const)("quits on a quick second press in %s mode, not on a late one", (mode) => {
  const { quit, press } = harness(mode);
  press();
  vi.advanceTimersByTime(QUIT_DOUBLE_PRESS_MS + 100);
  press();
  expect(quit).not.toHaveBeenCalled();
  vi.advanceTimersByTime(QUIT_DOUBLE_PRESS_MS - 100);
  press();
  expect(quit).toHaveBeenCalledOnce();
});

it("does not take two presses with another key between them as a double press", () => {
  const { quit, press, send } = harness("double-click");
  press();
  send({ key: "a", code: "KeyA" });
  press();
  expect(quit).not.toHaveBeenCalled();
});

it("keeps the double-press hint after the release until its time ends", () => {
  const { hints, press } = harness("double-click");
  press();
  expect(hints).toEqual([{ state: "down", mode: "double-click" }]);
  vi.advanceTimersByTime(QUIT_DOUBLE_PRESS_MS);
  expect(hints.at(-1)).toEqual({ state: "up" });
});

it("quits at once in direct mode", () => {
  const { hints, quit, send } = harness("direct");
  send();
  expect(quit).toHaveBeenCalledOnce();
  expect(hints).toEqual([]);
});

it.each([
  ["й", "KeyQ", true],
  ["ק", "KeyQ", true],
  ["q", "KeyA", true],
  ["a", "KeyQ", false],
  ["'", "KeyQ", false],
])("reads %s on %s by its letter, then by its physical key", (key, code, taken) => {
  const { preventDefault, send } = harness("hold", "linux");
  send({ key, code });
  expect(preventDefault).toHaveBeenCalledTimes(taken ? 1 : 0);
});

it.each([{ control: true }, { alt: true }, { shift: true }, { meta: false }])("ignores Q with other modifiers: %o", (change) => {
  const { preventDefault, quit, send } = harness("direct");
  send(change);
  expect(preventDefault).not.toHaveBeenCalled();
  expect(quit).not.toHaveBeenCalled();
});
