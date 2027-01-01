import { beforeEach, expect, it, vi } from "vitest";

const fake = vi.hoisted(() => ({ windows: true, switches: new Set<string>(), shownWith: [] as string[][], fail: false }));

vi.mock("electron", () => ({
  app: {
    commandLine: {
      hasSwitch: (name: string) => fake.switches.has(name),
      appendSwitch: (name: string) => void fake.switches.add(name),
      removeSwitch: (name: string) => void fake.switches.delete(name),
    },
  },
  BrowserWindow: class {
    webContents = { executeJavaScript: async () => true };
    loadURL = async () => {};
    isDestroyed = () => false;
    destroy = () => {};
    setAlwaysOnTop = () => {};
    setIgnoreMouseEvents = () => {};
    showInactive = () => {
      fake.shownWith.push([...fake.switches]);
      if (fake.fail) throw new Error("no window");
    };
  },
  screen: { getAllDisplays: () => [{ bounds: { x: 0, y: 0, width: 1000, height: 800 } }] },
}));
vi.mock("../src/main/platform", async (original) => ({ ...(await original<typeof import("../src/main/platform")>()), isWindows: () => fake.windows }));

import { CaptureTransition } from "../src/main/capture-transition";

const show = () => new CaptureTransition().show({ x: 10, y: 10, width: 100, height: 100 }, "data:,", { flash: true, fly: false }, null);

beforeEach(() => {
  fake.windows = true;
  fake.fail = false;
  fake.switches.clear();
  fake.shownWith = [];
});

it("shows the flash on Windows without the fade of the system, and for that window only", async () => {
  await show();
  expect(fake.shownWith).toEqual([["wm-window-animations-disabled"]]);
  expect([...fake.switches]).toEqual([]);
});

it("gives the animations back when the window does not open", async () => {
  fake.fail = true;
  await show();
  expect([...fake.switches]).toEqual([]);
});

it("keeps a switch that the user set, and changes nothing on other systems", async () => {
  fake.switches.add("wm-window-animations-disabled");
  await show();
  expect([...fake.switches]).toEqual(["wm-window-animations-disabled"]);
  fake.switches.clear();
  fake.windows = false;
  await show();
  expect(fake.shownWith.at(-1)).toEqual([]);
});
