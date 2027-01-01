import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { captureNiriWindow, niriSocket, niriSupported } from "../src/main/capture-linux-niri";

const PNG = Buffer.from("89504e470d0a1a0a00", "hex");
const editor = { id: 3, title: "Plan", app_id: "editor", pid: 42, layout: { window_size: [800, 400] } };
const own = { id: 9, title: "Skynet", app_id: "skynet", pid: process.pid, layout: { window_size: [900, 700] } };

let folder: string;
let server: net.Server;
let after: typeof editor;
let refuse: boolean;
let version = "";
let requests: unknown[];
const sockets = new Set<net.Socket>();

beforeEach(async () => {
  folder = fs.mkdtempSync(path.join(os.tmpdir(), "sk-niri-"));
  after = editor;
  refuse = false;
  requests = [];
  const streams = new Set<net.Socket>();
  const send = (socket: net.Socket, message: unknown) => socket.write(`${JSON.stringify(message)}\n`);
  server = net.createServer((socket) => {
    sockets.add(socket);
    socket.on("close", () => sockets.delete(socket)).on("error", () => {});
    socket.setEncoding("utf8").on("data", (line: string) => {
      const request = JSON.parse(line) as string | { Action: { ScreenshotWindow?: { path: string } } };
      requests.push(request);
      if (request === "EventStream") {
        streams.add(socket);
        send(socket, { Ok: "Handled" });
        send(socket, { WindowsChanged: { windows: [editor, own] } });
      } else if (request === "FocusedWindow") send(socket, { Ok: { FocusedWindow: editor } });
      else if (request === "Windows") send(socket, { Ok: { Windows: [after] } });
      else if (request === "Version") send(socket, { Ok: { Version: version } });
      else if (refuse) send(socket, { Err: "no" });
      else {
        const file = (request as { Action: { ScreenshotWindow?: { path: string } } }).Action.ScreenshotWindow?.path;
        if (file) {
          fs.writeFileSync(file, PNG);
          for (const stream of streams) send(stream, { ScreenshotCaptured: { path: file } });
        }
        send(socket, { Ok: "Handled" });
      }
    });
  });
  await new Promise<void>((resolve) => server.listen(path.join(folder, "niri"), resolve));
});
afterEach(async () => {
  await vi.waitFor(() => expect(sockets.size).toBe(0));
  await new Promise<void>((resolve) => server.close(() => resolve()));
  fs.rmSync(folder, { recursive: true, force: true });
});

it("uses niri only in its own session", () => {
  expect(niriSocket({ XDG_CURRENT_DESKTOP: "niri", NIRI_SOCKET: "/run/niri" })).toBe("/run/niri");
  expect(niriSocket({ XDG_CURRENT_DESKTOP: "GNOME", NIRI_SOCKET: "/run/niri" })).toBeNull();
  expect(niriSocket({ XDG_CURRENT_DESKTOP: "niri", NIRI_SOCKET: "/run/niri", FLATPAK_ID: "a" })).toBeNull();
});

it("takes the window in front, and brings the app to the front", async () => {
  const shot = await captureNiriWindow(path.join(folder, "niri"));
  expect(shot.png.equals(PNG)).toBe(true);
  expect(shot.window).toMatchObject({ pid: 42, title: "Plan", app: "editor", placeKnown: false, bounds: { width: 800, height: 400 } });
  await shot.feedback!.activate("Skynet");
  expect(requests.at(-1)).toEqual({ Action: { FocusWindow: { id: 9 } } });
});

it("does not name a window that changed during the picture", async () => {
  after = { ...editor, title: "Other" };
  const shot = await captureNiriWindow(path.join(folder, "niri"));
  expect(shot.png.equals(PNG)).toBe(true);
  expect(shot.window).toBeUndefined();
});

it("fails when niri refuses, and stops a wait for the window of the app", async () => {
  const shot = await captureNiriWindow(path.join(folder, "niri"));
  const waiting = shot.feedback!.activate("No such window");
  shot.feedback!.close();
  await expect(waiting).rejects.toThrow();
  refuse = true;
  await expect(captureNiriWindow(path.join(folder, "niri"))).rejects.toThrow("refused");
});

it("needs niri 25.11 or newer", async () => {
  for (const [text, ok] of [["25.11 (abc)", true], ["niri 26.04", true], ["25.08", false], ["24.12", false], ["unknown", false]] as const) {
    version = text;
    expect(await niriSupported(path.join(folder, "niri")), text).toBe(ok);
  }
});
