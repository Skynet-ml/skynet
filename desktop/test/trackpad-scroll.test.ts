import { EventEmitter } from "node:events";
import { expect, it, vi } from "vitest";
import { sendTrackpadScrolls } from "../src/main/trackpad-scroll";

it("tells the page only about the start and the end of a trackpad scroll", () => {
  const contents = Object.assign(new EventEmitter(), { send: vi.fn() });
  sendTrackpadScrolls(contents as unknown as Parameters<typeof sendTrackpadScrolls>[0]);
  for (const type of ["mouseMove", "gestureScrollBegin", "mouseWheel", "gestureScrollUpdate", "gestureScrollEnd"]) contents.emit("input-event", {}, { type });
  expect(contents.send.mock.calls).toEqual([["trackpad-scroll:begin"], ["trackpad-scroll:end"]]);
});
