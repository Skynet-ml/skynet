import { describe, expect, it } from "vitest";
import { pageCommand, parsePageKeys } from "../src/main/page-keys";

const press = (key: string, code: string, more = {}) => ({ key, code, meta: false, control: true, alt: false, shift: false, ...more });

describe("the user's keys for a page", () => {
  it("reads only the known commands", () => {
    expect(parsePageKeys(null)).toBeNull();
    expect(parsePageKeys("mod+r")).toBeNull();
    const keys = parsePageKeys([null, { command: "constructor", key: "mod+a" }, { command: "preview.find", key: 1 }, { command: "preview.find", key: "mod+g" }]);
    expect([...keys!]).toEqual([["mod+g", { type: "ask-find" }]]);
  });

  it("keeps the fixed keys without rules, and only the tab keys with rules", () => {
    const keys = parsePageKeys([{ command: "preview.refresh", key: "mod+e" }]);
    expect(pageCommand(null, press("r", "KeyR"), false, { type: "reload" })).toEqual({ type: "reload" });
    expect(pageCommand(keys, press("r", "KeyR"), false, { type: "reload" })).toBeNull();
    expect(pageCommand(keys, press("t", "KeyT"), false, { type: "new" })).toEqual({ type: "new" });
    expect(pageCommand(keys, press("e", "KeyE"), false, null)).toEqual({ type: "reload" });
  });

  it("knows a key by its place on another layout, and plus with Shift", () => {
    const keys = parsePageKeys([{ command: "preview.find", key: "mod+f" }, { command: "preview.zoomIn", key: "mod++" }]);
    expect(pageCommand(keys, press("\u05db", "KeyF"), false, null)).toEqual({ type: "ask-find" });
    expect(pageCommand(keys, press("+", "Equal", { shift: true }), false, null)).toEqual({ type: "zoom-step", step: 1 });
    expect(pageCommand(keys, press("f", "KeyF", { control: false, meta: true }), true, null)).toEqual({ type: "ask-find" });
    expect(pageCommand(keys, press("f", "KeyF"), true, null)).toBeNull();
  });
});
