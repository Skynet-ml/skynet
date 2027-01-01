/** Tells the page when two fingers touch and leave the trackpad. The page cannot see that by itself. */
import type { WebContents } from "electron";

/** Send the start and the end of each trackpad scroll of a page to that page. */
export function sendTrackpadScrolls(contents: Pick<WebContents, "on" | "send">): void {
  contents.on("input-event", (_event, input) => {
    if (input.type === "gestureScrollBegin") contents.send("trackpad-scroll:begin");
    else if (input.type === "gestureScrollEnd") contents.send("trackpad-scroll:end");
  });
}
