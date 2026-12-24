import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { PassThrough } from "node:stream";
import type { ChildProcess } from "node:child_process";
import { afterEach, describe, expect, it, vi } from "vitest";

import { removeControlFile, startControlServer, writeControlFile } from "../src/main/agent-browser";
import {
  AgentComputer,
  appBundlePath,
  isOwnApp,
  COMPUTER_CONTROL_FILE,
  DRIVER_SESSION,
  type DriverClient,
  type DriverResult,
  parseCombo,
  parseSnapshot,
  tierOf,
  USING_IDLE_MS,
  ACCESS_TIMEOUT_MS,
  MAX_IMAGE_SIDE,
} from "../src/main/agent-computer";
import { bundleIdOf, CuaDriver, findDriver, JsonRpcStdio, parseTraits, readTraits } from "../src/main/agent-computer-driver";

// Every test runs against a fake driver. Nothing here starts cua-driver or
// touches the real desktop.

const APPS = [
  { name: "Notes", bundle_id: "com.apple.Notes", pid: 101, running: true, launch_path: "/System/Applications/Notes.app" },
  { name: "Safari", bundle_id: "com.apple.Safari", pid: 102, running: true, launch_path: "/Applications/Safari.app" },
  { name: "Terminal", bundle_id: "com.apple.Terminal", pid: 103, running: true, launch_path: "/System/Applications/Utilities/Terminal.app" },
  { name: "Calculator", bundle_id: "com.apple.calculator", pid: 0, running: false, launch_path: "/System/Applications/Calculator.app" },
  { name: "Skynet", bundle_id: "com.skynetml.desktop", pid: 104, running: true, launch_path: "/Applications/Skynet.app" },
];

const ok = (structuredContent?: Record<string, unknown>, textValue = "ok"): DriverResult => ({ content: [{ type: "text", text: textValue }], structuredContent });

const win = (window_id: number, pid: number, z_index: number | null, [x, y, width, height]: number[], more: Record<string, unknown> = {}) => ({
  window_id,
  pid,
  title: "",
  z_index,
  layer: 0,
  is_on_screen: true,
  bounds: { x, y, width, height },
  ...more,
});

class FakeDriver implements DriverClient {
  calls: { tool: string; args: Record<string, unknown> }[] = [];
  apps: Record<string, unknown>[] = APPS;
  fail = new Set<string>();
  /** The app in front, for full-screen input. */
  front = "Notes";
  clipboardText = "copied words";
  /** Every normal window on the screen: the answer to list_windows with no pid. */
  screen: Record<string, unknown>[] = [win(21, 101, 1, [0, 0, 1000, 800]), win(22, 103, 0, [0, 0, 1000, 800])];
  /** Windows above the normal layer, which the driver lists only for their own pid. */
  floating: Record<string, unknown>[] = [];
  /** Windows that closed: the driver no longer lists them. */
  closed = new Set<number>();
  /** The window's elements; get_window_state returns the first max_elements of them, 250 by default. */
  elements: Record<string, unknown>[] = [
    { element_index: 0, element_token: "s1:0", role: "AXWindow", label: "Notes", depth: 0, frame: { x: 0, y: 0, width: 800, height: 600 } },
    { element_index: 1, element_token: "s1:1", role: "AXButton", label: "New Note", depth: 1, frame: { x: 10, y: 20, width: 30, height: 10 } },
    { element_index: 2, element_token: "s1:2", role: "AXTextArea", value: "hello", depth: 1 },
  ];
  /** Runs before each driver answer, so a test can act in the middle of a call. */
  before: (tool: string) => void | Promise<void> = () => {};

  async call(tool: string, args: Record<string, unknown>): Promise<DriverResult> {
    this.calls.push({ tool, args });
    await this.before(tool);
    if (this.fail.has(tool)) return { content: [{ type: "text", text: `${tool} broke` }], isError: true };
    switch (tool) {
      case "list_apps":
        return ok({ apps: this.apps.map((app) => ({ ...app, active: app.name === this.front })) });
      case "list_windows":
        return ok({
          windows: args.pid === undefined ? this.screen : [
            ...this.floating.filter((w) => w.pid === args.pid),
            { window_id: 7, pid: args.pid, layer: 0, bounds: { x: 0, y: 0, width: 800, height: 600 }, title: "Back", z_index: 1, is_on_screen: true },
            { window_id: 9, pid: args.pid, layer: 0, bounds: { x: 0, y: 0, width: 800, height: 600 }, title: "Front", z_index: 5, is_on_screen: true },
            { window_id: 11, pid: args.pid, layer: 0, bounds: { x: 0, y: 0, width: 800, height: 600 }, title: "Hidden", z_index: 9, is_on_screen: false },
          ].filter((w) => !this.closed.has(w.window_id as number)),
        });
      case "get_window_state":
        return {
          content: [
            { type: "image", data: "UE5H", mimeType: "image/png" },
            { type: "text", text: "tree" },
          ],
          structuredContent: {
            snapshot_id: "s1",
            elements: this.elements.slice(0, (args.max_elements as number | undefined) ?? 250),
            truncated: this.elements.length > ((args.max_elements as number | undefined) ?? 250),
          },
        };
      case "get_desktop_state":
        return { content: [{ type: "image", data: "U0NSRUVO", mimeType: "image/png" }], structuredContent: { screen_width: 1000, screen_height: 800, screenshot_width: 2000, screenshot_height: 1600 } };
      case "clipboard_read":
        return ok({ types: ["public.utf8-plain-text"], text: this.clipboardText }, "types");
      case "launch_app":
        return ok({ pid: 105, windows: [{ window_id: 3, pid: 105, title: "Calc", z_index: 1 }] });
      default:
        return ok();
    }
  }

  tools(): string[] {
    return this.calls.map((c) => c.tool);
  }
}

const textOf = (result: { content: { type: string; text?: string }[] }) =>
  result.content
    .filter((p) => p.type === "text")
    .map((p) => p.text)
    .join("\n");

/** Ask for apps and answer the card the way the user would. */
async function grant(computer: AgentComputer, apps: string[], allow = true, chat = "chat-1") {
  const pending = computer.run(chat, "request_access", { apps, reason: "to help" });
  await vi.waitFor(() => expect(computer.state().pending.length).toBe(1));
  const request = computer.state().pending[0];
  computer.respond(request.id, allow);
  return { request, result: await pending };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("tierOf", () => {
  it("makes browsers read-only, terminals and IDEs click-only and other apps full", () => {
    expect(tierOf({ name: "Safari", bundleId: "com.apple.Safari" })).toBe("read");
    expect(tierOf({ name: "Arc", bundleId: "company.thebrowser.Browser" })).toBe("read");
    expect(tierOf({ name: "Google Chrome", bundleId: "" })).toBe("read");
    expect(tierOf({ name: "Terminal", bundleId: "com.apple.Terminal" })).toBe("click");
    expect(tierOf({ name: "Visual Studio Code", bundleId: "com.microsoft.VSCode" })).toBe("click");
    expect(tierOf({ name: "PyCharm", bundleId: "com.jetbrains.pycharm" })).toBe("click");
    expect(tierOf({ name: "Cursor", bundleId: "com.todesktop.230313mzl4w4u92" })).toBe("click");
    expect(tierOf({ name: "Notes", bundleId: "com.apple.Notes" })).toBe("full");
    expect(tierOf({ name: "Codebook", bundleId: "x.codebook" })).toBe("full");
    for (const id of ["org.torproject.torbrowser", "com.openai.atlas", "ai.perplexity.comet", "net.librewolf.librewolf"]) expect(tierOf({ name: "x", bundleId: id }), id).toBe("read");
    for (const id of ["com.apple.ScriptEditor2", "com.apple.Automator", "com.apple.shortcuts", "org.tabby", "com.raycast.macos"]) expect(tierOf({ name: "x", bundleId: id }), id).toBe("click");
  });

  it("puts an app that the lists do not name in the tier that its Info.plist shows", async () => {
    const http = JSON.stringify([{ CFBundleURLSchemes: ["http", "https"] }]);
    expect(parseTraits(http, null, null)).toEqual({ browser: true, developer: false });
    expect(parseTraits(JSON.stringify([{ CFBundleURLSchemes: ["http"], LSHandlerRank: "None" }]), null, null).browser).toBe(false);
    expect(parseTraits(null, JSON.stringify([{ LSItemContentTypes: ["public.shell-script"] }]), null).developer).toBe(true);
    expect(parseTraits(null, JSON.stringify([{ CFBundleTypeExtensions: ["command"] }]), null).developer).toBe(true);
    expect(parseTraits(null, null, "public.app-category.developer-tools").developer).toBe(true);
    expect(parseTraits("not json", "{}", "public.app-category.games")).toEqual({ browser: false, developer: false });

    const traits = vi.fn(async (appPath: string) => (appPath.includes("Notes") ? { browser: true, developer: true } : null));
    const computer = new AgentComputer(new FakeDriver(), { traits });
    const { request } = await grant(computer, ["Notes"]);
    expect(request.apps[0].tier).toBe("read");
    expect(textOf(await computer.run("chat-1", "list_apps", { query: "notes" }))).toMatch(/tier read/);
  });

  it("allows only clicks when the Info.plist cannot be read", async () => {
    expect(tierOf({ name: "Tool", bundleId: "x.tool" }, null)).toBe("click");
    expect(tierOf({ name: "Safari", bundleId: "com.apple.Safari" }, null)).toBe("read");
    for (const traits of [async () => null, async () => Promise.reject(new Error("EACCES"))]) {
      const { request } = await grant(new AgentComputer(new FakeDriver(), { traits }), ["Notes"]);
      expect(request.apps[0].tier).toBe("click");
    }
    const driver = new FakeDriver();
    driver.apps = [{ name: "Tool", bundle_id: "x.tool", pid: 50, running: true }];
    const { request } = await grant(new AgentComputer(driver, { traits: async () => ({ browser: false, developer: false }) }), ["Tool"]);
    expect(request.apps[0].tier).toBe("click");
  });
});

describe("parseCombo", () => {
  it("splits modifiers from the key and maps aliases", () => {
    expect(parseCombo("cmd+shift+t")).toEqual({ modifiers: ["cmd", "shift"], key: "t" });
    expect(parseCombo("Command+Enter")).toEqual({ modifiers: ["cmd"], key: "return" });
    expect(parseCombo("escape")).toEqual({ modifiers: [], key: "escape" });
    expect(() => parseCombo("hyper+x")).toThrow(/not a modifier/);
    expect(() => parseCombo("")).toThrow(/empty/);
  });
});

describe("parseSnapshot", () => {
  it("writes one indexed line for each element with its center", () => {
    const parsed = parseSnapshot(
      {
        content: [],
        structuredContent: { snapshot_id: "s", elements: [{ element_index: 4, element_token: "s:4", role: "AXButton", label: "OK", depth: 2, frame: { x: 10, y: 10, w: 20, h: 10 } }] },
      },
      1,
    );
    expect(parsed?.lines).toEqual(['    [4] AXButton "OK" (20,15)']);
    expect(parsed?.snapshot.elements.get(4)).toEqual({ token: "s:4", center: [20, 15] });
    expect(parseSnapshot({ content: [] }, 1)).toBeNull();
  });
});

describe("AgentComputer access", () => {
  it("refuses every action on an app the user did not allow", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    const result = await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 2] });
    expect(result.isError).toBe(true);
    expect(textOf(result)).toMatch(/request_access/);
    expect(driver.tools()).not.toContain("click");
  });

  it("shows a card with tiers and icons, and grants only after Allow", async () => {
    const icon = vi.fn(async () => "data:image/png;base64,AA");
    const computer = new AgentComputer(new FakeDriver(), { icon });
    const changes = vi.fn();
    computer.onChange(changes);
    const { request, result } = await grant(computer, ["Notes", "com.apple.Safari", "Terminal", "Nope"]);
    expect(request.reason).toBe("to help");
    expect(request.apps.map((a) => [a.name, a.tier, a.icon])).toEqual([
      ["Notes", "full", "data:image/png;base64,AA"],
      ["Safari", "read", "data:image/png;base64,AA"],
      ["Terminal", "click", "data:image/png;base64,AA"],
    ]);
    expect(textOf(result)).toMatch(/The user allowed/);
    expect(textOf(result)).toMatch(/Not found on this Mac: Nope/);
    expect(computer.state().pending).toEqual([]);
    expect(changes).toHaveBeenCalled();
    expect(textOf(await computer.run("chat-1", "list_granted_applications", {}))).toMatch(/Notes.*full/);
  });

  it("keeps grants to one chat", async () => {
    const computer = new AgentComputer(new FakeDriver());
    await grant(computer, ["Notes"], true, "chat-1");
    const other = await computer.run("chat-2", "app_screenshot", { app: "Notes" });
    expect(other.isError).toBe(true);
  });

  it("reports a deny and grants nothing", async () => {
    const computer = new AgentComputer(new FakeDriver());
    const { result } = await grant(computer, ["Notes"], false);
    expect(textOf(result)).toMatch(/denied/);
    expect((await computer.run("chat-1", "app_screenshot", { app: "Notes" })).isError).toBe(true);
  });

  it("does not ask again for an allowed app, and refuses its own app", async () => {
    const computer = new AgentComputer(new FakeDriver(), { ownBundleIds: ["com.skynetml.desktop"] });
    await grant(computer, ["Notes"]);
    const again = await computer.run("chat-1", "request_access", { apps: ["Notes", "Skynet"] });
    expect(computer.state().pending).toEqual([]);
    expect(textOf(again)).toMatch(/Already allowed/);
    expect(textOf(again)).toMatch(/cannot control itself/);
  });

  it("refuses a dev build of itself by its pid or its .app path, whatever its bundle id", async () => {
    const byPid = new AgentComputer(new FakeDriver(), { ownPid: 104 });
    const refused = await byPid.run("chat-1", "request_access", { apps: ["Skynet"] });
    expect(textOf(refused)).toMatch(/cannot control itself: Skynet/);
    expect(byPid.state().pending).toEqual([]);
    const dev = { name: "Electron", bundleId: "com.skynet.desktop.dev", pid: 9, running: true, path: "/w/node_modules/electron/dist/Electron.app" };
    expect(isOwnApp(dev, { ownBundleIds: ["com.skynet.desktop.dev"] })).toBe(true);
    expect(isOwnApp({ ...dev, bundleId: "com.skynet.desktop.dev.1a2b3c4d" }, { ownBundleIds: ["com.skynet.desktop.dev"] })).toBe(true);
    expect(isOwnApp({ ...dev, bundleId: "com.skynet.desktop.developer" }, { ownBundleIds: ["com.skynet.desktop.dev"] })).toBe(false);
    expect(isOwnApp({ ...dev, bundleId: "com.github.Electron" }, { ownPath: appBundlePath("/w/node_modules/electron/dist/Electron.app/Contents/MacOS/Electron") })).toBe(true);
    expect(isOwnApp({ ...dev, bundleId: "com.github.Electron", path: "/Applications/Other.app" }, { ownPath: "/w/node_modules/electron/dist/Electron.app", ownPid: 1 })).toBe(false);
    expect(appBundlePath("/usr/bin/node")).toBeUndefined();
  });

  it("allows one open card for each chat", async () => {
    const computer = new AgentComputer(new FakeDriver());
    const first = computer.run("chat-1", "request_access", { apps: ["Notes"] });
    await vi.waitFor(() => expect(computer.state().pending.length).toBe(1));
    const second = await computer.run("chat-1", "request_access", { apps: ["Safari"] });
    expect(second.isError).toBe(true);
    computer.respond(computer.state().pending[0].id, false);
    await first;
  });

  it("denies a card that waits too long", async () => {
    vi.useFakeTimers();
    const computer = new AgentComputer(new FakeDriver());
    const pending = computer.run("chat-1", "request_access", { apps: ["Notes"] });
    await vi.waitFor(() => expect(computer.state().pending.length).toBe(1));
    await vi.advanceTimersByTimeAsync(ACCESS_TIMEOUT_MS + 1);
    expect(textOf(await pending)).toMatch(/denied/);
  });

  it("rejects bad input", async () => {
    const computer = new AgentComputer(new FakeDriver());
    expect((await computer.run("c", "request_access", { apps: [] })).isError).toBe(true);
    expect((await computer.run("c", "request_access", { apps: "Notes" })).isError).toBe(true);
    expect((await computer.run("c", "nope", {})).isError).toBe(true);
  });
});

describe("AgentComputer tiers", () => {
  it("lets a browser take screenshots but not click", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    await grant(computer, ["Safari"]);
    expect((await computer.run("chat-1", "app_screenshot", { app: "Safari" })).isError).toBeFalsy();
    const click = await computer.run("chat-1", "app_click", { app: "Safari", coordinate: [1, 1] });
    expect(click.isError).toBe(true);
    expect(textOf(click)).toMatch(/view only/);
    expect(driver.tools()).not.toContain("click");
  });

  it("lets a terminal take left clicks and scrolls only", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    await grant(computer, ["Terminal"]);
    expect((await computer.run("chat-1", "app_click", { app: "Terminal", coordinate: [5, 5] })).isError).toBeFalsy();
    expect((await computer.run("chat-1", "app_scroll", { app: "Terminal", dy: 3 })).isError).toBeFalsy();
    for (const [tool, input] of [
      ["app_type", { text: "rm -rf /" }],
      ["app_key", { combo: "return" }],
      ["app_click", { coordinate: [5, 5], button: "right" }],
      ["app_click", { coordinate: [5, 5], modifiers: ["cmd"] }],
      ["app_drag", { coordinate: [1, 1], to_coordinate: [2, 2] }],
      ["app_menu", { path: ["Edit", "Paste"] }],
    ] as const) {
      const result = await computer.run("chat-1", tool, { app: "Terminal", ...input });
      expect(result.isError, tool).toBe(true);
      expect(textOf(result)).toMatch(/left clicks and scrolls/);
    }
    expect(driver.tools()).not.toContain("type_text");
    expect(driver.tools()).not.toContain("press_key");
  });
});

describe("AgentComputer actions", () => {
  async function ready() {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    await grant(computer, ["Notes"]);
    return { driver, computer };
  }

  it("takes a screenshot of the front on-screen window with an element list", async () => {
    const { driver, computer } = await ready();
    const result = await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    expect(result.content[0]).toEqual({ type: "image", data: "UE5H", mimeType: "image/png" });
    const lines = textOf(result);
    expect(lines).toMatch(/window 9/);
    expect(lines).toMatch(/\[1\] AXButton "New Note" \(25,25\)/);
    expect(lines).toMatch(/\[2\] AXTextArea "hello"/);
    const state = driver.calls.find((c) => c.tool === "get_window_state");
    expect(state?.args).toMatchObject({ pid: 101, window_id: 9, tree_format: "elements", max_dimension: MAX_IMAGE_SIDE, session: DRIVER_SESSION });
    expect(computer.state().using).toEqual({ chat: "chat-1", name: "Notes", bundleId: "com.apple.Notes" });
  });

  it("clicks an element by its token and shows the cursor there first", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    const result = await computer.run("chat-1", "app_click", { app: "Notes", element_index: 1 });
    expect(result.isError).toBeFalsy();
    const tail = driver.calls.slice(-2);
    expect(tail[0]).toMatchObject({ tool: "move_cursor", args: { x: 25, y: 25, target: { kind: "window", pid: 101, window_id: 9 } } });
    expect(tail[1]).toMatchObject({ tool: "click", args: { element_token: "s1:1", button: "left" } });
  });

  it("clicks a coordinate in the window, with count and modifiers", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [40, 50], count: 2, modifiers: ["cmd"] });
    expect(driver.calls.at(-1)).toMatchObject({ tool: "click", args: { x: 40, y: 50, pid: 101, window_id: 9, count: 2, modifier: ["cmd"] } });
    expect(driver.calls.at(-2)).toMatchObject({ tool: "move_cursor", args: { x: 40, y: 50, target: { kind: "window", pid: 101, window_id: 9 } } });
  });

  it("turns on the cursor's click ripple once per driver session", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 2] });
    await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [3, 4] });
    const styled = () => driver.calls.filter((c) => c.tool === "set_agent_cursor_motion");
    expect(styled()).toHaveLength(1);
    expect(styled()[0].args).toMatchObject({ session: DRIVER_SESSION, effects: { ripple: "on" } });
    await computer.stop();
    await grant(computer, ["Notes"]);
    await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [5, 6] });
    expect(styled()).toHaveLength(2);
  });

  it("refuses an element that is not in the latest screenshot", async () => {
    const { computer } = await ready();
    const result = await computer.run("chat-1", "app_click", { app: "Notes", element_index: 1 });
    expect(result.isError).toBe(true);
    expect(textOf(result)).toMatch(/app_screenshot/);
  });

  it("types, replaces, presses keys and hotkeys", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_type", { app: "Notes", text: "hi", coordinate: [3, 4], mode: "replace" });
    expect(driver.calls.slice(-2).map((c) => c.tool)).toEqual(["hotkey", "type_text"]);
    expect(driver.calls.at(-1)?.args).toMatchObject({ text: "hi", x: 3, y: 4 });
    await computer.run("chat-1", "app_key", { app: "Notes", combo: "cmd+s" });
    expect(driver.calls.at(-1)).toMatchObject({ tool: "hotkey", args: { keys: ["cmd", "s"], pid: 101, window_id: 9 } });
    await computer.run("chat-1", "app_key", { app: "Notes", combo: "tab", repeat: 2 });
    expect(driver.calls.slice(-2).map((c) => [c.tool, c.args.key])).toEqual([
      ["press_key", "tab"],
      ["press_key", "tab"],
    ]);
  });

  it("types long text in short pieces that never split a character", async () => {
    const { driver, computer } = await ready();
    const family = "\u{1F468}\u200D\u{1F469}\u200D\u{1F467}";
    const text = `${"a".repeat(49)}${family}${"\u05E9\u05B8".repeat(40)}\r\n${"b".repeat(60)}`;
    const result = await computer.run("chat-1", "app_type", { app: "Notes", text, coordinate: [3, 4] });
    expect(textOf(result)).toContain(`Typed ${text.length} characters`);
    const sent = driver.calls.filter((c) => c.tool === "type_text").map((c) => c.args);
    const pieces = sent.map((a) => a.text as string);
    expect(pieces.join("")).toBe(text);
    expect(Math.max(...pieces.map((p) => p.length))).toBeLessThanOrEqual(50);
    expect(pieces.some((p) => p.includes(family))).toBe(true);
    for (const piece of pieces) expect(piece).not.toMatch(/^[\u05B8\n]/);
    // A second click at the point would move the caret into the typed text.
    expect(sent[0]).toMatchObject({ x: 3, y: 4 });
    for (const later of sent.slice(1)) {
      expect(later).not.toHaveProperty("x");
      expect(later).toMatchObject({ pid: 101, window_id: 9 });
    }
    // One character with a very long tail of marks still goes out in short pieces.
    driver.calls = [];
    await computer.run("chat-1", "app_type", { app: "Notes", text: `e${"\u0301".repeat(500)}` });
    for (const c of driver.calls.filter((c) => c.tool === "type_text")) expect((c.args.text as string).length).toBeLessThanOrEqual(50);
  });

  it("says how much it typed when a later piece fails", async () => {
    const { driver, computer } = await ready();
    let pieces = 0;
    driver.before = (tool) => {
      if (tool === "type_text" && ++pieces === 3) driver.fail.add("type_text");
    };
    const result = await computer.run("chat-1", "app_type", { app: "Notes", text: "x".repeat(200) });
    expect(result.isError).toBe(true);
    expect(textOf(result)).toMatch(/type_text broke[\s\S]*first 100 of 200 characters/);
  });

  it("acts only on the allowed app, never on one with a similar name", async () => {
    const driver = new FakeDriver();
    driver.apps = [{ name: "Note", pid: 50, running: true, launch_path: "/Applications/Note.app" }];
    const computer = new AgentComputer(driver);
    await grant(computer, ["Note"]);
    expect((await computer.run("chat-1", "app_screenshot", { app: "Note" })).isError).toBeFalsy();
    for (const other of [
      { name: "KeyNotes", bundle_id: "x.keynotes", pid: 60, running: true },
      { name: "Note", bundle_id: "x.other", pid: 61, running: true },
    ]) {
      driver.apps = [other];
      expect(textOf(await computer.run("chat-1", "app_screenshot", { app: "Note" }))).toMatch(/not running/);
    }
    expect(driver.calls.some((c) => c.args.pid === 60 || c.args.pid === 61)).toBe(false);
  });

  it("scrolls, drags, zooms and chooses a menu item", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_scroll", { app: "Notes", dy: -4 });
    expect(driver.calls.at(-1)).toMatchObject({ tool: "scroll", args: { direction: "up", amount: 4 } });
    await computer.run("chat-1", "app_drag", { app: "Notes", coordinate: [1, 2], to_coordinate: [3, 4] });
    expect(driver.calls.at(-1)).toMatchObject({ tool: "drag", args: { from_x: 1, from_y: 2, to_x: 3, to_y: 4 } });
    await computer.run("chat-1", "app_zoom", { app: "Notes", region: [0, 0, 10, 10] });
    expect(driver.calls.at(-1)).toMatchObject({ tool: "zoom", args: { x1: 0, y1: 0, x2: 10, y2: 10 } });
    expect((await computer.run("chat-1", "app_zoom", { app: "Notes", region: [5, 5, 1, 1] })).isError).toBe(true);
    await computer.run("chat-1", "app_menu", { app: "Notes", path: ["File", "New Note"] });
    expect(driver.calls.at(-1)).toMatchObject({ tool: "invoke_menu", args: { path: ["File", "New Note"] } });
  });

  it("uses the window the agent names", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1], window_id: 7 });
    expect(driver.calls.at(-1)?.args).toMatchObject({ window_id: 7 });
    const before = driver.calls.length;
    const foreign = await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1], window_id: 4242 });
    expect(textOf(foreign)).toMatch(/not a window of Notes/);
    expect(driver.calls.slice(before).map((c) => c.tool)).toEqual(["list_apps", "list_windows"]);
    // The refused window does not replace the good one.
    await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1] });
    expect(driver.calls.at(-1)?.args).toMatchObject({ window_id: 7 });
  });

  it("asks the agent to open an app that is not running", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    await grant(computer, ["Calculator"]);
    expect(textOf(await computer.run("chat-1", "app_screenshot", { app: "Calculator" }))).toMatch(/open_application/);
    const opened = await computer.run("chat-1", "open_application", { app: "Calculator" });
    expect(textOf(opened)).toMatch(/Opened Calculator/);
    expect(driver.calls.at(-1)).toMatchObject({ tool: "launch_app", args: { bundle_id: "com.apple.calculator" } });
  });

  it("returns a driver error to the agent", async () => {
    const { driver, computer } = await ready();
    driver.fail.add("click");
    const result = await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1] });
    expect(result.isError).toBe(true);
    expect(textOf(result)).toMatch(/click broke/);
  });

  it("runs a batch in order and stops at the first error", async () => {
    const { driver, computer } = await ready();
    const result = await computer.run(
      "chat-1",
      "app_batch",
      {
        app: "Notes",
        actions: [
          { action: "click", coordinate: [1, 1] },
          { action: "type", text: "x" },
          { action: "key", combo: "hyper+q" },
          { action: "screenshot" },
        ],
      },
    );
    expect(result.isError).toBe(true);
    expect(textOf(result)).toMatch(/The batch stopped at step 3/);
    expect(driver.tools()).not.toContain("get_window_state");
    expect(driver.tools()).toContain("type_text");
  });

  it("finds elements by role and text", async () => {
    const { driver, computer } = await ready();
    const result = await computer.run("chat-1", "app_ax_find", { app: "Notes", role: "button", title_contains: "New" });
    expect(textOf(result)).toMatch(/\[1\] AXButton "New Note"/);
    expect(textOf(result)).not.toMatch(/AXTextArea/);
    expect(driver.calls.at(-1)?.args).toMatchObject({ query: "New", include_screenshot: false });
  });

  const many = (count: number) => Array.from({ length: count }, (_, i) => ({ element_index: i, element_token: `s1:${i}`, role: i === count - 1 ? "AXButton" : "AXStaticText", label: `e${i}` }));

  it("finds a role after the first 250 elements, and says when a read is not complete", async () => {
    const { driver, computer } = await ready();
    driver.elements = many(300);
    expect(textOf(await computer.run("chat-1", "app_screenshot", { app: "Notes" }))).toMatch(/more elements\. Use app_ax_find/);
    const found = textOf(await computer.run("chat-1", "app_ax_find", { app: "Notes", role: "button" }));
    expect(found).toBe('[299] AXButton "e299"');
    expect(textOf(await computer.run("chat-1", "app_ax_find", { app: "Notes", role: "AXStaticText" }))).toMatch(/… 49 more elements/);
    driver.elements = many(2001);
    const cut = textOf(await computer.run("chat-1", "app_ax_find", { app: "Notes", role: "button" }));
    expect(cut).toMatch(/No element matches\.\n… The search did not reach the end of the window/);
  });

  it("refuses an action with no usable target, and never repeats the last point", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    await computer.run("chat-1", "app_click", { app: "Notes", element_index: 1 });
    await computer.run("chat-1", "app_drag", { app: "Notes", coordinate: [1, 2], to_coordinate: [3, 4] });
    driver.calls = [];
    const steps = [
      { action: "click" },
      { action: "click", element_index: "9" },
      { action: "type", text: "x", element_index: "9" },
      { action: "type", text: "x", element_index: "9", target: "focused" },
      { action: "key", combo: "tab", element_index: "9" },
      { action: "scroll", dy: 1, element_index: "9" },
    ];
    for (const step of steps) {
      const result = await computer.run("chat-1", "app_batch", { app: "Notes", actions: [step] });
      expect(result.isError, JSON.stringify(step)).toBe(true);
      expect(textOf(result)).toMatch(/Give coordinate or element_index/);
    }
    expect((await computer.run("chat-1", "app_click", { app: "Notes" })).isError).toBe(true);
    const window = await computer.run("chat-1", "app_batch", { app: "Notes", actions: [{ action: "click", coordinate: [1, 1], window_id: "7" }] });
    expect(textOf(window)).toMatch(/window_id must be a number/);
    expect(driver.tools().filter((t) => !t.startsWith("list_"))).toEqual([]);
  });

  it("sends nothing to another window after the last one closes, until a new screenshot", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    driver.closed.add(9);
    driver.calls = [];
    // The second round shows that the refusal lasts, and that a search alone does not end it.
    for (let round = 0; round < 2; round++) {
      for (const [tool, input] of [
        ["app_click", { coordinate: [1, 1] }],
        ["app_type", { text: "x" }],
        ["app_key", { combo: "tab" }],
        ["app_scroll", { dy: 1 }],
        ["app_drag", { coordinate: [1, 1], to_coordinate: [2, 2] }],
        ["app_menu", { path: ["File"] }],
        ["app_zoom", { region: [0, 0, 1, 1] }],
      ] as const) {
        const result = await computer.run("chat-1", tool, { app: "Notes", ...input });
        expect(result.isError, tool).toBe(true);
        expect(textOf(result)).toMatch(/window of your last screenshot of Notes closed.*app_screenshot/);
      }
      expect(textOf(await computer.run("chat-1", "app_ax_find", { app: "Notes" }))).toMatch(/This is window 7/);
    }
    driver.fail.add("get_window_state");
    expect((await computer.run("chat-1", "app_screenshot", { app: "Notes" })).isError).toBe(true);
    driver.fail.clear();
    expect((await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1] })).isError).toBe(true);
    expect(new Set(driver.tools())).toEqual(new Set(["list_apps", "list_windows", "get_window_state"]));
    expect(textOf(await computer.run("chat-1", "app_screenshot", { app: "Notes" }))).toMatch(/window 7/);
    expect((await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1] })).isError).toBeFalsy();
    expect(driver.calls.at(-1)).toMatchObject({ tool: "click", args: { window_id: 7 } });
  });

  it("asks for a new screenshot after the app restarts", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    driver.apps = APPS.map((app) => (app.name === "Notes" ? { ...app, pid: 201 } : app));
    expect(textOf(await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1] }))).toMatch(/window of your last screenshot of Notes closed/);
    expect(driver.tools()).not.toContain("click");
    // A window that the agent names is its own choice.
    expect((await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1], window_id: 7 })).isError).toBeFalsy();
  });

  it("open_application keeps the refusal", async () => {
    for (const closes of [true, false]) {
      const { driver, computer } = await ready();
      await computer.run("chat-1", "app_screenshot", { app: "Notes" });
      if (closes) driver.closed.add(9);
      await computer.run("chat-1", "open_application", { app: "Notes" });
      expect(textOf(await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1] }))).toMatch(/nothing was sent/);
      expect(driver.tools()).not.toContain("click");
      await computer.run("chat-1", "app_screenshot", { app: "Notes" });
      expect((await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1] })).isError).toBeFalsy();
    }
  });

  it("an app restart keeps the refusal after no window", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    [7, 9, 11].forEach((w) => driver.closed.add(w));
    const none = textOf(await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1] }));
    expect.soft(none).toMatch(/has no window\. Call open_application/);
    driver.closed.clear();
    driver.apps = APPS.map((app) => (app.name === "Notes" ? { ...app, pid: 201 } : app));
    expect(textOf(await computer.run("chat-1", "app_click", { app: "Notes", coordinate: [1, 1] }))).toMatch(/nothing was sent/);
    expect(driver.tools()).not.toContain("click");
  });

  it("opening an app with no screenshot yet does not block keys", async () => {
    const { computer } = await ready();
    await computer.run("chat-1", "open_application", { app: "Notes" });
    expect((await computer.run("chat-1", "app_key", { app: "Notes", combo: "cmd+n" })).isError).toBeFalsy();
  });

  it("a scroll refuses both axes", async () => {
    const { driver, computer } = await ready();
    expect.soft((await computer.run("chat-1", "app_scroll", { app: "Notes", dy: 2, dx: 3 })).isError).toBe(true);
    expect.soft(textOf(await computer.run("chat-1", "scroll", { coordinate: [1, 1], dy: 2, dx: 3 }))).toMatch(/not both/);
    expect(driver.tools()).not.toContain("scroll");
  });

  it("a combo with no key after the modifiers is refused", async () => {
    const { driver, computer } = await ready();
    expect(textOf(await computer.run("chat-1", "app_key", { app: "Notes", combo: "cmd++" }))).toMatch(/shift\+=/);
    expect(driver.tools()).not.toContain("press_key");
  });

  it("ignores inputs that no tool offers", async () => {
    const { driver, computer } = await ready();
    await computer.run("chat-1", "app_type", { app: "Notes", text: "x", overwrite_existing: true });
    expect(driver.tools()).toContain("type_text");
    expect(driver.tools()).not.toContain("hotkey");
    const key = await computer.run("chat-1", "app_batch", { app: "Notes", actions: [{ action: "key", key: "tab" }] });
    expect(textOf(key)).toMatch(/combo is required/);
    expect(textOf(await computer.run("chat-1", "key", { key: "tab" }))).toMatch(/combo is required/);
    driver.apps = [...APPS].reverse();
    expect(textOf(await computer.run("chat-1", "list_apps", { running_first: false })).split("\n").at(-1)).toMatch(/Calculator/);
  });

  it("lists apps and windows", async () => {
    const { computer } = await ready();
    const apps = textOf(await computer.run("chat-1", "list_apps", { query: "a" }));
    expect(apps).toMatch(/Safari — com.apple.Safari — running — tier read/);
    expect(apps.split("\n").at(-1)).toMatch(/Calculator/);
    expect(textOf(await computer.run("chat-1", "app_list_windows", { app: "Notes" }))).toMatch(/window_id 11: "Hidden" \(not on screen\)/);
  });
});

describe("AgentComputer stop and release", () => {
  it("Stop denies open cards, takes back grants and ends the driver session", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    await grant(computer, ["Notes"]);
    await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    const pending = computer.run("chat-1", "request_access", { apps: ["Safari"] });
    await vi.waitFor(() => expect(computer.state().pending.length).toBe(1));
    await computer.stop();
    expect(textOf(await pending)).toMatch(/pressed Stop/);
    expect(computer.state()).toEqual({ pending: [], using: null, access: false });
    expect(driver.calls.at(-1)).toEqual({ tool: "end_session", args: { session: DRIVER_SESSION } });
    expect((await computer.run("chat-1", "app_screenshot", { app: "Notes" })).isError).toBe(true);
  });

  it("app_release ends the session but keeps the grants", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    await grant(computer, ["Notes"]);
    await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    expect(textOf(await computer.run("chat-1", "app_release", { app: "Notes" }))).toMatch(/Released Notes/);
    expect(computer.state().using).toBeNull();
    expect(driver.tools()).toContain("end_session");
    expect((await computer.run("chat-1", "app_screenshot", { app: "Notes" })).isError).toBeFalsy();
  });

  it("clears the using bar after the agent goes idle", async () => {
    const computer = new AgentComputer(new FakeDriver());
    await grant(computer, ["Notes"]);
    vi.useFakeTimers();
    await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    expect(computer.state().using).not.toBeNull();
    await vi.advanceTimersByTimeAsync(USING_IDLE_MS + 1);
    expect(computer.state().using).toBeNull();
  });
});

/** Answer the one open card of a chat the way the user would. */
async function answer(computer: AgentComputer, kind: string, allow: boolean, chat = "chat-1") {
  await vi.waitFor(() => expect(computer.state().pending.filter((p) => p.chat === chat).length).toBe(1));
  const request = computer.state().pending.find((p) => p.chat === chat);
  expect(request?.kind).toBe(kind);
  expect(request?.apps).toEqual([]);
  computer.respond(request!.id, allow);
  return request!;
}

describe("AgentComputer full-screen control", () => {
  it("asks with its own card before any full-screen call, and shows the screen bar until release", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    const before = await computer.run("chat-1", "screenshot", {});
    expect(before.isError).toBe(true);
    expect(textOf(before)).toMatch(/request_full_control/);
    const asked = computer.run("chat-1", "request_full_control", { reason: "to drag between apps" });
    const card = await answer(computer, "screen", true);
    expect(card.reason).toBe("to drag between apps");
    expect(textOf(await asked)).toMatch(/allowed full-screen control/);
    expect(computer.state().using).toEqual({ chat: "chat-1", name: "", bundleId: "", screen: true });
    const shot = await computer.run("chat-1", "screenshot", {});
    expect(shot.content[0]).toEqual({ type: "image", data: "U0NSRUVO", mimeType: "image/png" });
    expect(driver.calls.find((c) => c.tool === "get_desktop_state")?.args).toEqual({ max_image_dimension: MAX_IMAGE_SIDE, session: DRIVER_SESSION });
    expect(textOf(await computer.run("chat-1", "release_full_control", {}))).toMatch(/Released/);
    expect(computer.state().using).toBeNull();
    expect((await computer.run("chat-1", "screenshot", {})).isError).toBe(true);
  });

  it("reports a deny, and gives the screen to one chat at a time", async () => {
    const computer = new AgentComputer(new FakeDriver());
    const denied = computer.run("chat-1", "request_full_control", {});
    await answer(computer, "screen", false);
    expect(textOf(await denied)).toMatch(/denied/);
    const allowed = computer.run("chat-1", "request_full_control", {});
    await answer(computer, "screen", true);
    await allowed;
    const other = await computer.run("chat-2", "request_full_control", {});
    expect(other.isError).toBe(true);
    expect(textOf(other)).toMatch(/Another chat/);
  });

  it("sends input only to an allowed app in front, at its tier, and never while Skynet is in front", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver, { ownBundleIds: ["com.skynetml.desktop"] });
    const held = computer.run("chat-1", "request_full_control", {});
    await answer(computer, "screen", true);
    await held;
    const notAllowed = await computer.run("chat-1", "left_click", { coordinate: [5, 6] });
    expect(textOf(notAllowed)).toMatch(/not allowed in this chat/);
    await grant(computer, ["Notes", "Terminal"]);
    const blind = await computer.run("chat-1", "left_click", { coordinate: [5, 6] });
    expect(textOf(blind)).toMatch(/Call screenshot first/);
    await computer.run("chat-1", "screenshot", {});
    const clicked = await computer.run("chat-1", "left_click", { coordinate: [5, 6], count: 2 });
    expect(clicked.isError).toBeFalsy();
    expect(driver.calls.at(-1)).toEqual({
      tool: "click",
      args: { target: { kind: "desktop", display_id: "primary" }, x: 5, y: 6, button: "left", count: 2, session: DRIVER_SESSION },
    });
    await computer.run("chat-1", "type", { text: "hi" });
    expect(driver.calls.at(-1)).toMatchObject({ tool: "type_text", args: { target: { kind: "desktop" }, text: "hi" } });
    await computer.run("chat-1", "key", { combo: "cmd+s" });
    expect(driver.calls.at(-1)).toMatchObject({ tool: "hotkey", args: { keys: ["cmd", "s"] } });
    await computer.run("chat-1", "scroll", { coordinate: [1, 1], dy: 3 });
    expect(driver.calls.at(-1)).toMatchObject({ tool: "scroll", args: { direction: "down", amount: 3, x: 1, y: 1 } });
    await computer.run("chat-1", "left_click_drag", { coordinate: [1, 1], to_coordinate: [9, 9] });
    expect(driver.calls.at(-1)).toMatchObject({ tool: "drag", args: { from_x: 1, to_y: 9, target: { kind: "desktop" } } });
    driver.front = "Terminal";
    const typed = await computer.run("chat-1", "type", { text: "rm" });
    expect(textOf(typed)).toMatch(/terminal, an IDE or a script tool/);
    driver.front = "Skynet";
    const own = await computer.run("chat-1", "left_click", { coordinate: [5, 6] });
    expect(textOf(own)).toMatch(/cannot control itself/);
    expect(driver.calls.filter((c) => c.tool === "type_text")).toHaveLength(1);
  });

  async function screen(driver: FakeDriver) {
    const computer = new AgentComputer(driver);
    await grant(computer, ["Notes", "Calculator"]);
    const held = computer.run("chat-1", "request_full_control", {});
    await answer(computer, "screen", true);
    await held;
    return computer;
  }

  it("refuses system shortcuts, in any order, case or alias", async () => {
    const driver = new FakeDriver();
    const computer = await screen(driver);
    for (const combo of [
      "cmd+space", "Command + SPACE", "option+cmd+space", "ctrl+space", "ctrl+option+space", "ctrl+cmd+space", "alt+space",
      "cmd+tab", "shift+cmd+tab", "option+tab",
      "ctrl+up", "control+down", "ctrl+left", "ctrl+shift+right", "ctrl+1", "ctrl+shift+2",
      "cmd+shift+3", "shift+cmd+4", "cmd+shift+5", "cmd+shift+6", "ctrl+cmd+shift+4",
      "option+cmd+escape", "alt+Meta+esc", "shift+option+cmd+escape", "cmd+escape",
      "ctrl+cmd+q", "cmd+shift+q", "option+shift+cmd+q", "option+cmd+d", "option+cmd+8", "option+cmd+=", "option+cmd+-",
      "ctrl+option+left", "ctrl+option+cmd+k",
      // These are lock and log out on French and Dvorak layouts, and services that send text to other apps.
      "ctrl+cmd+a", "cmd+shift+a", "cmd+shift+option+a", "ctrl+cmd+x", "cmd+shift+x", "cmd+shift+[", "cmd+shift+f", "cmd+shift+l", "cmd+shift+m", "cmd+shift+y", "ctrl+cmd+shift+f", "cmd+shift+option+s",
      "cmd+shift+z", "cmd+shift+t", "cmd+option+h", "cmd+option+/", "cmd+option+f",
      "f3", "f4", "f11", "cmd+f5", "ctrl+f2", "fn+e", "fn+left", "fn", "globe", "cmd", "cmd+shift", "cmd++", "ctrl+ctrl",
      "volume_up", "power", "launchpad", "cmd space", "cmd+#", "ש",
    ]) {
      const result = await computer.run("chat-1", "key", { combo });
      expect(result.isError, combo).toBe(true);
      expect(textOf(result), combo).toMatch(/open_application/);
      expect(textOf(result), combo).toMatch(/app_key/);
    }
    expect(driver.tools()).not.toContain("hotkey");
    expect(driver.tools()).not.toContain("press_key");
  });

  it("keeps the shortcuts of the app in front", async () => {
    const driver = new FakeDriver();
    const computer = await screen(driver);
    for (const combo of [
      "return", "escape", "tab", "space", "a", "7", "/", "delete", "forward_delete", "up", "home", "pagedown",
      "cmd+s", "cmd+shift+s", "cmd+q", "cmd+w", "cmd+n", "cmd+`", "cmd+,", "cmd+=", "cmd+1", "cmd+a", "cmd+shift+g",
      "ctrl+tab", "ctrl+shift+tab", "ctrl+a", "ctrl+cmd+f", "ctrl+cmd+up", "shift+tab", "shift+space", "option+left", "cmd+right", "cmd+shift+up", "option+delete", "shift+return",
    ]) {
      const result = await computer.run("chat-1", "key", { combo });
      expect(result.isError, `${combo}: ${textOf(result)}`).toBeFalsy();
    }
  });

  it("sends only known modifiers with a click", async () => {
    const driver = new FakeDriver();
    const computer = await screen(driver);
    await computer.run("chat-1", "screenshot", {});
    expect((await computer.run("chat-1", "left_click", { coordinate: [5, 6], modifiers: ["Command", "shift"] })).isError).toBeFalsy();
    expect(driver.calls.at(-1)?.args.modifier).toEqual(["cmd", "shift"]);
    const before = driver.tools().filter((t) => t === "click").length;
    for (const modifier of ["fn", "globe", "space"]) expect((await computer.run("chat-1", "left_click", { coordinate: [5, 6], modifiers: [modifier] })).isError, modifier).toBe(true);
    expect(driver.tools().filter((t) => t === "click")).toHaveLength(before);
  });

  it("stops typing when another app comes to the front", async () => {
    // Calculator is allowed too, but the text was for Notes.
    for (const next of ["Safari", "Calculator"]) {
      const driver = new FakeDriver();
      const computer = await screen(driver);
      driver.before = (tool) => {
        if (tool === "type_text") driver.front = next;
      };
      const result = await computer.run("chat-1", "type", { text: "x".repeat(500) });
      expect(result.isError).toBe(true);
      expect(textOf(result)).toMatch(/first 50 of 500 characters/);
      expect(driver.tools().filter((t) => t === "type_text")).toHaveLength(1);
    }
  });

  it("does not take an app with the name of an allowed app for that app", async () => {
    const driver = new FakeDriver();
    const computer = await screen(driver);
    await computer.run("chat-1", "screenshot", {});
    const twin = { name: "Notes", pid: 101, running: true };
    driver.apps = [twin];
    expect(textOf(await computer.run("chat-1", "type", { text: "x" }))).toMatch(/not allowed in this chat/);
    driver.apps = [{ ...APPS[0], name: "Front", pid: 200 }, twin];
    driver.front = "Front";
    expect(textOf(await computer.run("chat-1", "left_click", { coordinate: [5, 6] }))).toMatch(/not allowed in this chat/);
    expect(driver.tools()).not.toContain("type_text");
    expect(driver.tools()).not.toContain("click");
  });

  it("Stop takes back full-screen control", async () => {
    const computer = new AgentComputer(new FakeDriver());
    const held = computer.run("chat-1", "request_full_control", {});
    await answer(computer, "screen", true);
    await held;
    await computer.stop();
    expect(computer.state().using).toBeNull();
    expect((await computer.run("chat-1", "screenshot", {})).isError).toBe(true);
  });
});

describe("AgentComputer full-screen pointer", () => {
  const NOTES_LEFT = win(21, 101, 1, [0, 0, 500, 800]);
  async function held(windows: Record<string, unknown>[], host = {}) {
    const driver = new FakeDriver();
    driver.screen = windows;
    const computer = new AgentComputer(driver, { ownBundleIds: ["com.skynetml.desktop"], ...host });
    await grant(computer, ["Notes", "Terminal"]);
    const asked = computer.run("chat-1", "request_full_control", {});
    await answer(computer, "screen", true);
    await asked;
    await computer.run("chat-1", "screenshot", {});
    const act = async (tool: string, input: Record<string, unknown>) => {
      const from = driver.calls.length;
      const result = await computer.run("chat-1", tool, input);
      const sent = driver.calls.slice(from).some((c) => ["click", "scroll", "drag"].includes(c.tool));
      expect(sent).toBe(!result.isError);
      return textOf(result);
    };
    return { driver, computer, act };
  }

  // The screenshot has two pixels for each point, so x 1200 is 600 points.
  const LEFT = [100, 100];
  const RIGHT = [1200, 100];

  it("refuses each point over Skynet while an allowed app is in front", async () => {
    const { act } = await held([NOTES_LEFT, win(30, 104, 0, [0, 0, 1000, 800])]);
    expect(await act("left_click", { coordinate: LEFT })).toMatch(/Clicked/);
    expect(await act("left_click", { coordinate: RIGHT })).toMatch(/cannot control itself/);
    expect(await act("scroll", { coordinate: RIGHT, dy: 1 })).toMatch(/cannot control itself/);
    expect(await act("left_click_drag", { coordinate: LEFT, to_coordinate: RIGHT })).toMatch(/cannot control itself/);
    expect(await act("left_click_drag", { coordinate: RIGHT, to_coordinate: LEFT })).toMatch(/cannot control itself/);
  });

  it("refuses a floating Skynet window that only the list for its pid shows", async () => {
    const { driver, act } = await held([win(21, 101, 1, [0, 0, 1000, 800])], { ownBundleIds: [], ownPid: 104 });
    driver.floating = [win(31, 104, 9, [500, 0, 500, 800], { layer: 3 })];
    expect(await act("left_click", { coordinate: LEFT })).toMatch(/Clicked/);
    expect(await act("left_click", { coordinate: RIGHT })).toMatch(/cannot control itself/);
  });

  it("checks the grant and the tier of the app under the point", async () => {
    const { act } = await held([NOTES_LEFT, win(22, 103, 0, [500, 0, 250, 800]), win(23, 102, 0, [750, 0, 250, 800])]);
    expect(await act("left_click", { coordinate: RIGHT })).toMatch(/Clicked/);
    expect(await act("left_click", { coordinate: RIGHT, button: "right" })).toMatch(/only left clicks/);
    expect(await act("left_click_drag", { coordinate: LEFT, to_coordinate: RIGHT })).toMatch(/only left clicks/);
    expect(await act("left_click", { coordinate: [1600, 100] })).toMatch(/Safari is not allowed|com.apple.Safari is not allowed/);
  });

  it("sends nothing when the window under the point is not known", async () => {
    for (const windows of [
      [NOTES_LEFT],
      [win(40, 999, 1, [0, 0, 1000, 800])],
      [{ ...win(40, 101, 1, [0, 0, 1000, 800]), pid: undefined }],
      [win(40, 101, null, [0, 0, 1000, 800])],
      [win(21, 101, 1, [0, 0, 1000, 800]), { ...win(40, 103, 0, [0, 0, 1, 1]), bounds: undefined }],
    ]) {
      const { act } = await held(windows);
      expect(await act("left_click", { coordinate: RIGHT })).toMatch(/cannot tell which app/);
    }
  });
});

describe("AgentComputer end of access", () => {
  async function full(computer: AgentComputer, chat = "chat-1") {
    await grant(computer, ["Notes"], true, chat);
    const screen = computer.run(chat, "request_full_control", {});
    await answer(computer, "screen", true, chat);
    await screen;
    const read = computer.run(chat, "read_clipboard", {});
    await answer(computer, "clipboard", true, chat);
    await read;
  }

  it("ends the screen and the clipboard with the turn, and keeps the app grants", async () => {
    const computer = new AgentComputer(new FakeDriver());
    await full(computer);
    computer.turnEnded("chat-2");
    expect(computer.state().using?.screen).toBe(true);
    computer.turnEnded("chat-1");
    expect(computer.state()).toEqual({ pending: [], using: null, access: true });
    expect((await computer.run("chat-1", "screenshot", {})).isError).toBe(true);
    expect((await computer.run("chat-1", "app_screenshot", { app: "Notes" })).isError).toBeFalsy();
    const again = computer.run("chat-1", "read_clipboard", {});
    await answer(computer, "clipboard", false);
    await again;
  });

  it("ends all access of a closed chat and none of another chat", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    await full(computer);
    await grant(computer, ["Notes"], true, "chat-2");
    await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    await computer.run("chat-2", "app_screenshot", { app: "Notes" });
    await computer.chatEnded("chat-1");
    expect((await computer.run("chat-1", "app_screenshot", { app: "Notes" })).isError).toBe(true);
    expect((await computer.run("chat-2", "app_click", { app: "Notes", element_index: 1 })).isError).toBeFalsy();
    expect(driver.tools()).not.toContain("end_session");
    expect(computer.state().access).toBe(true);
    await computer.chatEnded("chat-2");
    expect(computer.state()).toEqual({ pending: [], using: null, access: false });
    expect(driver.tools().at(-1)).toBe("end_session");
  });

  it("keeps access visible while the agent is idle", async () => {
    const computer = new AgentComputer(new FakeDriver());
    expect(computer.state().access).toBe(false);
    await grant(computer, ["Notes"]);
    expect(computer.state()).toEqual({ pending: [], using: null, access: true });
  });

  it("does not click an element from another chat's screenshot", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    await grant(computer, ["Notes"], true, "chat-1");
    await grant(computer, ["Notes"], true, "chat-2");
    await computer.run("chat-1", "app_screenshot", { app: "Notes" });
    expect(textOf(await computer.run("chat-2", "app_click", { app: "Notes", element_index: 1 }))).toMatch(/app_screenshot/);
    await computer.run("chat-2", "app_release", {});
    expect((await computer.run("chat-1", "app_click", { app: "Notes", element_index: 1 })).isError).toBeFalsy();
  });

  it("opens one card for requests sent together, and merges with earlier grants", async () => {
    const computer = new AgentComputer(new FakeDriver());
    const first = computer.run("chat-1", "request_access", { apps: ["Notes"] });
    const others = await Promise.all(["request_access", "request_full_control", "read_clipboard"].map((tool) => computer.run("chat-1", tool, { apps: ["Safari"] })));
    for (const other of others) expect(textOf(other)).toMatch(/already waits/);
    await answerAny(computer);
    await first;
    await grant(computer, ["Safari"]);
    expect(textOf(await computer.run("chat-1", "list_granted_applications", {}))).toMatch(/Notes[\s\S]*Safari/);
  });

  it("does not bring back grants when Stop comes during a request", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver, { icon: async () => (void (await computer.stop()), undefined) });
    computer["grants"].set("chat-1", new Map([["com.apple.Safari", { name: "Safari", bundleId: "com.apple.Safari", tier: "read" }]]));
    const result = await computer.run("chat-1", "request_access", { apps: ["Notes"] });
    expect(textOf(result)).toMatch(/pressed Stop/);
    expect(computer.state()).toEqual({ pending: [], using: null, access: false });
  });

  it("sends no more input after Stop or after the caller goes away", async () => {
    const gone = new AbortController();
    for (const end of [(c: AgentComputer) => void c.stop(), () => gone.abort(new Error("The caller closed the connection."))]) {
      const driver = new FakeDriver();
      const computer = new AgentComputer(driver);
      await grant(computer, ["Notes"]);
      driver.before = (tool) => {
        if (tool === "press_key") end(computer);
      };
      const result = await computer.run("chat-1", "app_batch", { app: "Notes", actions: [{ action: "key", combo: "tab", repeat: 5 }, { action: "type", text: "x" }] }, gone.signal);
      expect(result.isError).toBe(true);
      expect(driver.tools().filter((t) => t === "press_key")).toHaveLength(1);
      expect(driver.tools()).not.toContain("type_text");
    }
  });

  it("types no more after Stop, in one app or on the full screen", async () => {
    for (const tool of ["app_type", "type"]) {
      const driver = new FakeDriver();
      const computer = new AgentComputer(driver);
      await full(computer);
      driver.before = (name) => {
        if (name === "type_text") void computer.stop();
      };
      const result = await computer.run("chat-1", tool, { app: "Notes", text: "x".repeat(5000) });
      expect(textOf(result)).toMatch(/pressed Stop/);
      const sent = driver.calls.filter((c) => c.tool === "type_text");
      expect(sent).toHaveLength(1);
      expect((sent[0].args.text as string).length).toBeLessThanOrEqual(50);
    }
  });

  it("closes an open card without a grant when the caller goes away", async () => {
    const computer = new AgentComputer(new FakeDriver());
    const gone = new AbortController();
    const asked = computer.run("chat-1", "request_access", { apps: ["Notes"] }, gone.signal);
    await vi.waitFor(() => expect(computer.state().pending.length).toBe(1));
    gone.abort(new Error("The caller closed the connection."));
    expect((await asked).isError).toBe(true);
    expect(computer.state()).toEqual({ pending: [], using: null, access: false });
  });
});

async function answerAny(computer: AgentComputer) {
  await vi.waitFor(() => expect(computer.state().pending.length).toBe(1));
  computer.respond(computer.state().pending[0].id, true);
}

describe("AgentComputer clipboard", () => {
  it("asks once for each chat with its own card, then reads and writes", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    const read = computer.run("chat-1", "read_clipboard", { reason: "to paste your link" });
    const card = await answer(computer, "clipboard", true);
    expect(card.reason).toBe("to paste your link");
    expect(textOf(await read)).toMatch(/copied words/);
    expect(driver.calls.find((c) => c.tool === "clipboard_read")?.args).toEqual({ include_text: true, session: DRIVER_SESSION });
    expect((await computer.run("chat-1", "write_clipboard", { text: "new" })).isError).toBeFalsy();
    expect(driver.calls.at(-1)).toEqual({ tool: "clipboard_write", args: { text: "new", session: DRIVER_SESSION } });
    expect(computer.state().pending).toEqual([]);
    const other = computer.run("chat-2", "read_clipboard", {});
    await answer(computer, "clipboard", false, "chat-2");
    expect(textOf(await other)).toMatch(/denied clipboard access/);
  });

  it("reads or writes nothing on a deny, and asks again after Stop", async () => {
    const driver = new FakeDriver();
    const computer = new AgentComputer(driver);
    const denied = computer.run("chat-1", "write_clipboard", { text: "x" });
    await answer(computer, "clipboard", false);
    expect((await denied).isError).toBe(true);
    const allowed = computer.run("chat-1", "read_clipboard", {});
    await answer(computer, "clipboard", true);
    await allowed;
    await computer.stop();
    const again = computer.run("chat-1", "read_clipboard", {});
    await answer(computer, "clipboard", false);
    expect((await again).isError).toBe(true);
    expect(driver.tools().filter((t) => t.startsWith("clipboard_"))).toEqual(["clipboard_read"]);
  });

  it("says when the clipboard holds no text", async () => {
    const driver = new FakeDriver();
    driver.clipboardText = "";
    const computer = new AgentComputer(driver);
    const read = computer.run("chat-1", "read_clipboard", {});
    await answer(computer, "clipboard", true);
    expect(textOf(await read)).toMatch(/no plain text/);
  });
});

describe("computer control server", () => {
  const dirs: string[] = [];
  afterEach(() => {
    for (const dir of dirs.splice(0)) fs.rmSync(dir, { recursive: true, force: true });
  });

  it("passes the chat id from the body to the tools", async () => {
    const run = vi.fn(async () => ({ content: [{ type: "text" as const, text: "ok" }] }));
    const server = await startControlServer({ run });
    try {
      const response = await fetch(`${server.url}/tool`, {
        method: "POST",
        headers: { authorization: `Bearer ${server.token}`, "content-type": "application/json" },
        body: JSON.stringify({ name: "list_apps", input: { query: "n" }, chat: "conv-1" }),
      });
      expect(response.status).toBe(200);
      expect(run).toHaveBeenCalledWith("conv-1", "list_apps", { query: "n" }, expect.any(AbortSignal));
      const bad = await fetch(`${server.url}/tool`, { method: "POST", headers: { authorization: "Bearer nope" }, body: "{}" });
      expect(bad.status).toBe(401);
    } finally {
      await server.close();
    }
  });

  it("writes its own 0600 control file next to the browser's", () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skcu-test-"));
    dirs.push(dir);
    const file = writeControlFile(dir, { url: "http://127.0.0.1:1", token: "t" }, COMPUTER_CONTROL_FILE);
    expect(path.basename(file)).toBe("agent-computer.json");
    expect(fs.statSync(file).mode & 0o777).toBe(0o600);
    removeControlFile(dir, COMPUTER_CONTROL_FILE);
    expect(fs.existsSync(file)).toBe(false);
  });
});

describe("findDriver", () => {
  it("prefers CUA_DRIVER_PATH, then the user bin, then the app bundle", () => {
    expect(findDriver({ CUA_DRIVER_PATH: "/x/cua" }, (f) => f === "/x/cua")).toBe("/x/cua");
    expect(findDriver({}, (f) => f.endsWith("/.local/bin/cua-driver"))).toMatch(/\.local\/bin\/cua-driver$/);
    expect(findDriver({}, (f) => f.startsWith("/Applications/"))).toBe("/Applications/CuaDriver.app/Contents/MacOS/cua-driver");
    expect(findDriver({}, () => false)).toBeNull();
  });
});

/** A fake child process with stdin and stdout streams. */
function fakeChild(): ChildProcess & { stdinLines: () => unknown[]; reply: (message: unknown) => void } {
  const child = new EventEmitter() as ChildProcess & { stdinLines: () => unknown[]; reply: (message: unknown) => void };
  const stdin = new PassThrough();
  const stdout = new PassThrough();
  let written = "";
  stdin.on("data", (chunk: Buffer) => (written += String(chunk)));
  Object.assign(child, { stdin, stdout, stderr: new PassThrough(), exitCode: null, killed: false });
  child.kill = vi.fn(() => {
    (child as { killed: boolean }).killed = true;
    return true;
  }) as ChildProcess["kill"];
  child.stdinLines = () =>
    written
      .split("\n")
      .filter(Boolean)
      .map((line) => JSON.parse(line) as unknown);
  child.reply = (message) => stdout.write(`${JSON.stringify(message)}\n`);
  return child;
}

describe("JsonRpcStdio", () => {
  it("matches answers to requests, answers ping and refuses other server requests", async () => {
    const child = fakeChild();
    const rpc = new JsonRpcStdio(child);
    const answer = rpc.request("tools/call", { name: "x" });
    child.reply({ jsonrpc: "2.0", id: 99, method: "ping" });
    child.reply({ jsonrpc: "2.0", id: 100, method: "sampling/createMessage" });
    child.reply({ jsonrpc: "2.0", method: "notifications/message", params: {} });
    child.reply({ jsonrpc: "2.0", id: 1, result: { content: [] } });
    await expect(answer).resolves.toEqual({ content: [] });
    await vi.waitFor(() =>
      expect(child.stdinLines()).toEqual([
        { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "x" } },
        { jsonrpc: "2.0", id: 99, result: {} },
        { jsonrpc: "2.0", id: 100, error: { code: -32601, message: "Method not found" } },
      ]),
    );
  });

  it("rejects an error answer, a timeout and a stopped child", async () => {
    const child = fakeChild();
    const rpc = new JsonRpcStdio(child);
    const failing = rpc.request("a", {});
    child.reply({ jsonrpc: "2.0", id: 1, error: { message: "bad" } });
    await expect(failing).rejects.toThrow("bad");
    await expect(rpc.request("b", {}, 20)).rejects.toThrow(/did not answer/);
    const open = rpc.request("c", {});
    child.emit("exit", 1, null);
    await expect(open).rejects.toThrow(/stopped/);
    expect(rpc.closed).toBe(true);
    await expect(rpc.request("d", {})).rejects.toThrow(/stopped/);
  });
});

describe("CuaDriver", () => {
  it("starts serve, then the MCP client, and calls tools through it", async () => {
    const children: ReturnType<typeof fakeChild>[] = [];
    const spawn = vi.fn((_cmd: string, args: string[]) => {
      const child = fakeChild();
      children.push(child);
      if (args[0] === "serve") {
        const socket = args[args.indexOf("--socket") + 1];
        fs.writeFileSync(socket, "");
      } else {
        // Answer initialize, then the tool call.
        child.stdin?.on("data", (chunk: Buffer) => {
          for (const line of String(chunk).split("\n").filter(Boolean)) {
            const message = JSON.parse(line) as { id?: number; method: string };
            if (message.id === undefined) continue;
            child.reply({ jsonrpc: "2.0", id: message.id, result: message.method === "initialize" ? {} : { content: [{ type: "text", text: "done" }] } });
          }
        });
      }
      return child;
    });
    const driver = new CuaDriver("/bin/cua", { spawn: spawn as never, hostBundleId: "com.skynetml.desktop" });
    try {
      const result = await driver.call("list_apps", {});
      expect(result.content).toEqual([{ type: "text", text: "done" }]);
      expect(spawn.mock.calls[0][1].slice(0, 2)).toEqual(["serve", "--embedded"]);
      expect(spawn.mock.calls[0][1]).toContain("--host-bundle-id");
      expect(spawn.mock.calls[1][1].slice(0, 2)).toEqual(["mcp", "--embedded"]);
      const socket = spawn.mock.calls[0][1][3];
      expect(Buffer.byteLength(socket)).toBeLessThan(104);
      expect(fs.statSync(path.dirname(socket)).mode & 0o777).toBe(0o700);
      const env = (spawn.mock.calls[0] as unknown as [string, string[], { env: NodeJS.ProcessEnv }])[2].env;
      expect(env.CUA_DRIVER_EMBEDDED).toBe("1");
      expect(children[1].stdinLines().map((m) => (m as { method: string }).method)).toEqual(["initialize", "notifications/initialized", "tools/call"]);
      // A second call reuses the same children.
      await driver.call("list_apps", {});
      expect(spawn).toHaveBeenCalledTimes(2);
      // After the daemon stops, the next call starts both again.
      children[0].emit("exit", 0, null);
      await driver.call("list_apps", {});
      expect(spawn).toHaveBeenCalledTimes(4);
    } finally {
      await driver.close();
    }
  });

  it("fails when the daemon stops at start", async () => {
    const spawn = vi.fn(() => {
      const child = fakeChild();
      (child as { exitCode: number | null }).exitCode = 3;
      return child;
    });
    const driver = new CuaDriver("/bin/cua", { spawn: spawn as never, socketWaitMs: 200 });
    await expect(driver.call("list_apps", {})).rejects.toThrow(/stopped at start/);
    await driver.close();
  });

  it("rejects, and does not crash the app, when the daemon cannot start", async () => {
    const driver = new CuaDriver("/nonexistent/cua-driver");
    await expect(driver.call("list_apps", {})).rejects.toThrow(/ENOENT/);
    await driver.close();
  });

  it("stops at once when a signal ends the daemon at start", async () => {
    const child = fakeChild();
    const driver = new CuaDriver("/bin/cua", { spawn: (() => (setTimeout(() => Object.assign(child, { signalCode: "SIGKILL" }), 5), child)) as never });
    await expect(driver.call("list_apps", {})).rejects.toThrow(/SIGKILL/);
  });

  describe("quit with real child processes", () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skcu-quit-"));
    const pids = path.join(dir, "pids");
    const binary = path.join(dir, "cua");
    // "slow" never opens its socket, so quit comes during the start.
    fs.writeFileSync(
      binary,
      `#!${process.execPath}
const a = process.argv.slice(2);
require("fs").appendFileSync(${JSON.stringify(pids)}, process.pid + "\\n");
if (a[0] === "serve") {
  if (!process.env.SKCU_SLOW) require("net").createServer().listen(a[a.indexOf("--socket") + 1]);
  setInterval(() => {}, 1000);
} else {
  require("readline").createInterface({ input: process.stdin }).on("line", (line) => {
    const m = JSON.parse(line);
    if (m.id) console.log(JSON.stringify({ jsonrpc: "2.0", id: m.id, result: { content: [] } }));
  });
}
`,
    );
    fs.chmodSync(binary, 0o755);
    const started = () => (fs.existsSync(pids) ? fs.readFileSync(pids, "utf8").split("\n").filter(Boolean).map(Number) : []);
    const alive = (pid: number) => {
      try {
        process.kill(pid, 0);
        return true;
      } catch {
        return false;
      }
    };
    afterEach(() => {
      for (const pid of started()) if (alive(pid)) process.kill(pid, "SIGKILL");
      fs.rmSync(pids, { force: true });
      vi.unstubAllEnvs();
    });

    it("leaves no process when quit comes during the start", async () => {
      vi.stubEnv("SKCU_SLOW", "1");
      const driver = new CuaDriver(binary);
      const call = driver.call("list_apps", {});
      call.catch(() => undefined);
      await vi.waitFor(() => expect(started()).toHaveLength(1), 5_000);
      // Quit does not wait for the promise.
      void driver.close();
      await vi.waitFor(() => expect(started().some(alive)).toBe(false), 5_000);
      await expect(call).rejects.toThrow(/closed/);
      await expect(driver.call("list_apps", {})).rejects.toThrow(/closed/);
      expect(started()).toHaveLength(1);
    });

    it("leaves no process when quit comes after the start", async () => {
      const driver = new CuaDriver(binary);
      await driver.call("list_apps", {});
      expect(started()).toHaveLength(2);
      void driver.close();
      await vi.waitFor(() => expect(started().some(alive)).toBe(false), 5_000);
    });
  });
});

describe("bundleIdOf", () => {
  it.runIf(process.platform === "darwin")("reads the id that the build has", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skcu-id-"));
    fs.mkdirSync(path.join(dir, "Contents"));
    fs.writeFileSync(
      path.join(dir, "Contents", "Info.plist"),
      '<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>CFBundleIdentifier</key><string>com.skynetml.desktop.staging</string></dict></plist>',
    );
    try {
      expect(await bundleIdOf(dir)).toBe("com.skynetml.desktop.staging");
      expect(await bundleIdOf(path.join(dir, "none"))).toBeUndefined();
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});

describe("readTraits", () => {
  const plist = (body: string) => `<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>${body}</dict></plist>`;

  it.runIf(process.platform === "darwin")("tells a missing key from a failed read, and does not keep a failed read", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skcu-traits-"));
    const file = path.join(dir, "Contents", "Info.plist");
    fs.mkdirSync(path.dirname(file));
    try {
      expect(await readTraits(dir)).toBeNull();
      fs.writeFileSync(file, "not a plist");
      expect(await readTraits(dir)).toBeNull();
      // A date has no JSON form, so plutil cannot give this key.
      fs.writeFileSync(file, plist("<key>CFBundleDocumentTypes</key><array><dict><key>d</key><date>2026-01-01T00:00:00Z</date></dict></array>"));
      expect(await readTraits(dir)).toBeNull();
      fs.writeFileSync(file, plist("<key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>"));
      expect(await readTraits(dir)).toEqual({ browser: false, developer: true });
      // A good answer stays.
      fs.rmSync(file);
      expect(await readTraits(dir)).toEqual({ browser: false, developer: true });
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it.runIf(process.platform === "darwin")("reads an iPad app, which has no Contents folder", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skcu-traits-"));
    fs.mkdirSync(path.join(dir, "WrappedBundle"));
    fs.writeFileSync(path.join(dir, "WrappedBundle", "Info.plist"), plist(""));
    try {
      expect(await readTraits(dir)).toEqual({ browser: false, developer: false });
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});
