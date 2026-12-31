import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { fitImage } from "./fit-image.ts";

const MB = 1024 * 1024;
type Drawing = { width: number; height: number; type: string; quality: number; background: string | null };
const drawings: Drawing[] = [];
let closed = 0;

/** A fake of the browser's decoder and canvas: `sizeOf` tells how large each encoded picture is. */
function browser(width: number, height: number, sizeOf: (drawing: Drawing) => number, writes = ["image/webp", "image/jpeg", "image/png"]) {
  Object.assign(globalThis, {
    createImageBitmap: async () => ({ width, height, close: () => void closed++ }),
    OffscreenCanvas: class {
      painted = false;
      background: string | null = null;
      width: number;
      height: number;
      constructor(width: number, height: number) {
        this.width = width;
        this.height = height;
      }
      getContext() {
        const context = {
          fillStyle: "",
          fillRect: () => void (this.background = context.fillStyle),
          drawImage: () => void (this.painted = true),
        };
        return context;
      }
      async convertToBlob({ type, quality }: { type: string; quality: number }) {
        const drawing = { width: this.width, height: this.height, type, quality, background: this.background };
        // An empty canvas only shows which type the browser can write.
        if (this.painted) drawings.push(drawing);
        const written = writes.includes(type) ? type : "image/png";
        return new Blob([new Uint8Array(this.painted ? sizeOf(drawing) : 1)], { type: written });
      }
    },
  });
}
const picture = (name: string, type: string, size = 11 * MB) => new File([new Uint8Array(size)], name, { type });
const fitted = async (file: File) => {
  const result = await fitImage(file, 10 * MB);
  assert.ok("file" in result, JSON.stringify(result));
  return { name: result.file.name, type: result.file.type, size: result.file.size };
};

afterEach(() => {
  drawings.length = 0;
  closed = 0;
  Reflect.deleteProperty(globalThis, "createImageBitmap");
  Reflect.deleteProperty(globalThis, "OffscreenCanvas");
});

test("a photo with a long edge above 2000 pixels keeps its type and name", async () => {
  browser(4000, 3000, () => 2 * MB);
  assert.deepEqual(await fitted(picture("photo.png", "image/png")), { name: "photo.png", type: "image/png", size: 2 * MB });
  assert.deepEqual(drawings, [{ width: 2000, height: 1500, type: "image/png", quality: 0.92, background: null }]);
  assert.equal(closed, 1);
});

test("a small photo above 2000 pixels becomes smaller too, and each other small picture stays as it is", async () => {
  browser(2400, 1200, () => MB);
  assert.deepEqual(await fitted(picture("shot.jpg", "image/jpeg", 2 * MB)), { name: "shot.jpg", type: "image/jpeg", size: MB });
  assert.deepEqual(drawings.splice(0).map(({ width, height }) => [width, height]), [[2000, 1000]]);
  const kept = async (file: File) => assert.equal((await fitImage(file, 10 * MB) as { file: File }).file, file);
  await kept(picture("moves.gif", "image/gif", 2 * MB));
  await kept(picture("wide.webp", "image/webp", 2 * MB));
  browser(2000, 1200, () => MB);
  await kept(picture("fits.png", "image/png", 2 * MB));
  assert.deepEqual(drawings, []);
  browser(2400, 1200, () => MB, []);
  Object.assign(globalThis, { OffscreenCanvas: class { getContext = () => null; } });
  await kept(picture("no-canvas.png", "image/png", 2 * MB));
  Object.assign(globalThis, { createImageBitmap: async () => Promise.reject(new Error("broken")) });
  assert.deepEqual(await fitImage(picture("broken.png", "image/png", 2 * MB), 10 * MB), { problem: "unreadable" });
  Reflect.deleteProperty(globalThis, "createImageBitmap");
  await kept(picture("no-decoder.png", "image/png", 2 * MB));
});

test("a picture that is still too large loses quality first, then size", async () => {
  browser(1000, 500, ({ width, quality }) => (width < 1000 && quality < 0.9 ? 9 * MB : 12 * MB));
  assert.deepEqual(await fitted(picture("my.old.gif", "image/gif")), { name: "my.old.webp", type: "image/webp", size: 9 * MB });
  assert.deepEqual(drawings.map(({ width, quality }) => [width, quality]), [[1000, 0.92], [1000, 0.85], [1000, 0.78], [1000, 0.68], [750, 0.92], [750, 0.85]]);
});

test("without WebP the picture is a JPEG on white", async () => {
  browser(1000, 500, () => MB, ["image/jpeg", "image/png"]);
  assert.deepEqual(await fitted(picture("a.webp", "image/webp")), { name: "a.jpg", type: "image/jpeg", size: MB });
  assert.equal(drawings[0]!.background, "#ffffff");
});

test("a picture that cannot fit or cannot open is refused", async () => {
  browser(1000, 500, () => 11 * MB);
  assert.deepEqual(await fitImage(picture("a.png", "image/png"), 10 * MB), { problem: "too_large" });
  assert.equal(drawings.length, 12);
  assert.deepEqual(await fitImage(Object.defineProperty(picture("b.png", "image/png", 1), "size", { value: 50 * MB + 1 }), 10 * MB), { problem: "too_large" });
  Object.assign(globalThis, { createImageBitmap: async () => Promise.reject(new Error("broken")) });
  assert.deepEqual(await fitImage(picture("c.png", "image/png"), 10 * MB), { problem: "unreadable" });
});
