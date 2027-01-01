import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { Variant } from "dbus-next";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { LinuxWindow } from "../src/main/capture-linux-session";
import { readLinuxWindowText } from "../src/main/linux-window-text";
import { type FakeAnswer, type FakeBus, type FakeMessage, startFakeBus } from "./fake-bus";

interface Node {
  role: string;
  number?: number;
  name?: string;
  text?: string;
  value?: number;
  at?: [number, number, number, number];
  active?: boolean;
  children?: string[];
}

const WINDOW: LinuxWindow = { id: 0, pid: 42, app: "Editor", title: "Plan", bounds: { x: 10, y: 20, width: 800, height: 400 }, placeKnown: true };
const PLACE = { bounds: WINDOW.bounds, imageSize: { width: 1600, height: 800 } };
const FRAME: [number, number, number, number] = [10, 20, 800, 400];

let folder: string;
let bus: FakeBus;
let nodes: Record<string, Node>;
let owners: Record<string, number>;

function answer({ member, path: at, destination, body }: FakeMessage): FakeAnswer | undefined {
  if (member === "GetAddress") return { signature: "s", body: [bus.address] };
  if (member === "GetConnectionUnixProcessID") return { signature: "u", body: [owners[String(body[0])]] };
  const reference = (name: string) => (name.startsWith(":") ? [name, "/org/a11y/atspi/accessible/root"] : [destination, `/n/${name}`]);
  const references = (names: string[]): FakeAnswer => ({ signature: "a(so)", body: [names.map(reference)] });
  if (destination === "org.a11y.atspi.Registry") return references(Object.keys(owners));
  if (at.endsWith("/root")) return references(nodes[destination]!.children!);
  const node = nodes[at.slice(3)]!;
  if (member === "GetChildren") return references(node.children ?? []);
  if (member === "GetRole") return { signature: "u", body: [node.number ?? 1] };
  if (member === "GetRoleName") return { signature: "s", body: [node.role] };
  if (member === "GetState") return { signature: "au", body: [[node.active ? 2 : 0, 0]] };
  if (member === "GetExtents" && node.at) return { signature: "(iiii)", body: [node.at] };
  if (member === "GetText") return { signature: "s", body: [node.text] };
  const property = { Name: node.name ?? "", Description: "", CharacterCount: node.text?.length, CurrentValue: node.value }[String(body[1])];
  if (property === undefined) return undefined;
  return { signature: "v", body: [new Variant(typeof property === "string" ? "s" : body[1] === "CurrentValue" ? "d" : "i", property)] };
}

beforeEach(async () => {
  folder = fs.mkdtempSync(path.join(os.tmpdir(), "sk-bus-"));
  owners = { ":1.20": 7, ":1.21": 42 };
  nodes = {
    ":1.20": { role: "application", children: ["other"] },
    ":1.21": { role: "application", children: ["main"] },
    other: { role: "frame", name: "Plan", at: FRAME, children: [] },
    main: { role: "frame", name: "⠙ Plan", at: [11, 20, 800, 399], children: ["panel", "secret", "level"] },
    panel: { role: "panel", at: [10, 60, 400, 200], children: ["hello", "save"] },
    hello: { role: "label", name: "Hello", at: [20, 70, 100, 20] },
    save: { role: "push button", name: "Save", at: [20, 100, 50, 20] },
    secret: { role: "password text", number: 40, name: "Password", text: "hunter2", at: [20, 130, 50, 20], children: ["inside"] },
    inside: { role: "label", name: "hidden" },
    level: { role: "entry", value: 0.5, at: [20, 160, 50, 20] },
  };
  bus = await startFakeBus(folder, answer);
  vi.stubEnv("DBUS_SESSION_BUS_ADDRESS", bus.address);
});
afterEach(async () => {
  await vi.waitFor(() => expect(bus.open()).toBe(0));
  vi.unstubAllEnvs();
  await bus.close();
  fs.rmSync(folder, { recursive: true, force: true });
});

it("reads the window of the picture, with places in the picture", async () => {
  const read = await readLinuxWindowText(WINDOW, PLACE);
  expect(read).toMatchObject({ text: "⠙ Plan\nHello\nSave\n0.5", truncated: false });
  expect(read!.tree!.root).toMatchObject({
    role: "frame",
    children: [
      { role: "group", children: [{ role: "static_text", name: "Hello", bounds: { x: 20, y: 100, width: 200, height: 40 } }, { role: "button", name: "Save" }] },
      { role: "text_field", value: "0.5" },
    ],
  });
});

it("never asks a password field for more than its role", async () => {
  await readLinuxWindowText(WINDOW, PLACE);
  expect(new Set(bus.calls.filter(({ path: at }) => at === "/n/secret").map(({ member }) => member))).toEqual(new Set(["GetRole", "GetRoleName"]));
  expect(bus.calls.some(({ path: at }) => at === "/n/inside")).toBe(false);
});

it("gives no places when the desktop or the program does not know them", async () => {
  const places = async (window: LinuxWindow) => JSON.stringify((await readLinuxWindowText(window, PLACE))!.tree!.root.children).includes("bounds");
  expect(await places(WINDOW)).toBe(true);
  expect(await places({ ...WINDOW, placeKnown: false })).toBe(false);
  // Every element at the corner of the window.
  for (const node of Object.values(nodes)) if (node.at) node.at = [10, 20, node.at[2], node.at[3]];
  expect(await places(WINDOW)).toBe(false);
});

it("reads nothing when it is not certain which window it is", async () => {
  // The window of a sandboxed program has another process number.
  const sandboxed = { ...WINDOW, pid: 5 };
  expect(await readLinuxWindowText(sandboxed, PLACE)).toBeNull();
  nodes.main!.active = true;
  expect((await readLinuxWindowText(sandboxed, PLACE))?.text).toContain("Hello");
  expect(await readLinuxWindowText({ ...WINDOW, title: "Other" }, PLACE)).toBeNull();
  expect(await readLinuxWindowText({ ...WINDOW, bounds: { ...WINDOW.bounds, width: 700 } }, PLACE)).toBeNull();
  expect(await readLinuxWindowText({ ...sandboxed, title: "" }, PLACE)).toBeNull();
});

it("finds the window by its content size, and a window without a title only in its own process", async () => {
  nodes.main!.at = [10, 50, 800, 370];
  const clientBounds = { x: 10, y: 50, width: 800, height: 370 };
  expect(await readLinuxWindowText(WINDOW, PLACE)).toBeNull();
  expect((await readLinuxWindowText({ ...WINDOW, clientBounds }, PLACE))?.text).toContain("Hello");
  nodes.main!.name = "";
  expect((await readLinuxWindowText({ ...WINDOW, title: "", clientBounds }, PLACE))?.text).toContain("Hello");
});
