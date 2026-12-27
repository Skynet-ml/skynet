import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { watchWindowUse, WINDOW_USE_FILE } from "../src/main/remote-focus";

class FakeWindow extends EventEmitter {
  focused = false;
  webContents = new EventEmitter();
  isFocused = () => this.focused;
  focus() {
    this.focused = true;
    this.emit("focus");
  }
  blur() {
    this.focused = false;
    this.emit("blur");
  }
}

let dir: string;
let win: FakeWindow;
let time: number;
let lines: string[];
const use = () => JSON.parse(fs.readFileSync(path.join(dir, WINDOW_USE_FILE), "utf8")) as unknown;
const input = () => win.webContents.emit("input-event");

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "remote-focus-"));
  win = new FakeWindow();
  time = 1_000_000;
  lines = [];
  watchWindowUse(win, dir, (line) => lines.push(line), () => time);
});

afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));

describe("watchWindowUse", () => {
  it("writes a private file when the window gets the focus", () => {
    win.focus();
    expect(use()).toEqual({ focused: true, used_at: 1_000_000 });
    if (process.platform !== "win32") expect(fs.statSync(path.join(dir, WINDOW_USE_FILE)).mode & 0o777).toBe(0o600);
    expect(fs.readdirSync(dir)).toEqual([WINDOW_USE_FILE]);
  });

  it("keeps the last use, at most one time in five seconds", () => {
    win.focus();
    time += 4_999;
    input();
    expect(use()).toEqual({ focused: true, used_at: 1_000_000 });
    time += 1;
    input();
    expect(use()).toEqual({ focused: true, used_at: 1_005_000 });
  });

  it("keeps the time of the last use when the focus goes away", () => {
    win.focus();
    time += 30_000;
    win.blur();
    expect(use()).toEqual({ focused: false, used_at: 1_000_000 });
  });

  it("does not count the pointer over a window without the focus", () => {
    win.focus();
    win.blur();
    time += 10_000;
    input();
    expect(use()).toEqual({ focused: false, used_at: 1_000_000 });
  });

  it("sees input in a window that had the focus before the watch started", () => {
    win.focused = true;
    input();
    expect(use()).toEqual({ focused: true, used_at: 1_000_000 });
  });

  it("goes on after the clock moves back", () => {
    win.focus();
    time -= 3_600_000;
    input();
    expect(use()).toEqual({ focused: true, used_at: time });
  });

  it("removes the focus when the window closes", () => {
    win.focus();
    win.focused = false;
    win.emit("closed");
    expect(use()).toEqual({ focused: false, used_at: 1_000_000 });
  });

  it("does not stop the app when the file cannot be written", () => {
    fs.rmSync(dir, { recursive: true });
    win.focus();
    expect(lines).toHaveLength(1);
    expect(lines[0]).toContain("could not save the window use");
  });
});
