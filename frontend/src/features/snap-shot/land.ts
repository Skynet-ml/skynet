/** Finds the place in the composer where the picture on the screen flies to. */
import { captureBridge } from "./bridge";

const TILE = "[data-media-tile]";
/** About half a second: a chat that did not take the picture shows no tile. */
const MAX_FRAMES = 30;

const frame = () => new Promise<void>((done) => requestAnimationFrame(() => done()));

/** Add the picture to the draft, then tell the desktop app where its tile is. */
export async function landPicture(add: () => void): Promise<void> {
  const before = new Set(document.querySelectorAll(TILE));
  add();
  let width = -1;
  for (let count = 0; count < MAX_FRAMES; count += 1) {
    await frame();
    const tile = [...document.querySelectorAll(TILE)].find((each) => !before.has(each));
    if (!tile) continue;
    const rect = tile.getBoundingClientRect();
    // A new tile opens its place first, so its size is right when it stays the same.
    if (rect.width === width && width > 0) {
      const { x, y, height } = rect;
      return captureBridge()?.land?.({ x, y, width, height });
    }
    width = rect.width;
  }
  return captureBridge()?.land?.(null);
}
