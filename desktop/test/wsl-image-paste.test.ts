import { EventEmitter } from "node:events";
import type { WebContents } from "electron";
import { expect, it, vi } from "vitest";
import { takeWslImagePaste, trackWslImagePaste } from "../src/main/wsl-image-paste";

const PNG = new Uint8Array([137, 80, 78, 71]);
const PASTE = { type: "keyDown", control: true, alt: false, meta: false, shift: false, isAutoRepeat: false, code: "KeyV", key: "v" };

function page() {
  const contents = Object.assign(new EventEmitter(), { focused: true, isFocused: () => contents.focused });
  trackWslImagePaste(contents as unknown as WebContents);
  const press = (change = {}) => contents.emit("before-input-event", {}, { ...PASTE, ...change });
  return { contents, press, take: (read: () => Promise<Uint8Array | null>) => takeWslImagePaste(contents as unknown as WebContents, read) };
}

it("reads the picture one time for each press of the paste key", async () => {
  const { press, take } = page();
  const read = vi.fn(async () => PNG);
  expect(await take(read)).toBeNull();
  press();
  expect(await take(read)).toBe(PNG);
  expect(await take(read)).toBeNull();
  expect(read).toHaveBeenCalledTimes(1);
});

it.each([{ shift: true }, { alt: true }, { meta: true }, { control: false }, { isAutoRepeat: true }, { code: "KeyC", key: "c" }])("does not read after another key: %o", async (change) => {
  const { press, take } = page();
  const read = vi.fn(async () => PNG);
  press();
  press(change);
  expect(await take(read)).toBeNull();
  expect(read).not.toHaveBeenCalled();
});

it("does not read after an old press or after the user left the window", async () => {
  const { contents, press, take } = page();
  const read = vi.fn(async () => PNG);
  const now = vi.spyOn(performance, "now").mockReturnValue(0);
  press();
  now.mockReturnValue(1001);
  expect(await take(read)).toBeNull();
  now.mockRestore();
  press();
  contents.emit("blur");
  expect(await take(read)).toBeNull();
  expect(read).not.toHaveBeenCalled();
});

it("gives no picture to a page that lost the focus during the read", async () => {
  const { contents, press, take } = page();
  let finish = (_png: Uint8Array) => {};
  press();
  const first = take(() => new Promise((resolve) => (finish = resolve)));
  contents.focused = false;
  finish(PNG);
  expect(await first).toBeNull();
});

it("gives the picture of a second press while the first one is open", async () => {
  const { press, take } = page();
  let finish = (_png: Uint8Array) => {};
  press();
  const first = take(() => new Promise((resolve) => (finish = resolve)));
  press();
  const other = new Uint8Array([1]);
  expect(await take(async () => other)).toBe(other);
  finish(PNG);
  expect(await first).toBe(PNG);
});
