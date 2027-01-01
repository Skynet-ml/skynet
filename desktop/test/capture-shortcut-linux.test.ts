import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { Variant } from "dbus-next";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LinuxShortcut, PortalShortcut, portalTrigger, startNiriEndpoint } from "../src/main/capture-shortcut-linux";
import { CaptureShortcutConfig } from "../src/main/capture-shortcut-config";
import { type FakeAnswer, type FakeBus, type FakeMessage, startFakeBus } from "./fake-bus";

const ROOT = "/org/freedesktop/portal/desktop";
const SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts";
const OWNER = ":1.50";
const APP = "com.skynet.desktop";

let folder: string;
let bus: FakeBus;
let owner: string;
let version: number;
let bindStatus: number;
let autoBind: boolean;
let label: string;
let register: FakeAnswer;
let nameReply: number;
let foreign: boolean;
let session: string;
let bound: { path: string; id: string; about: Record<string, Variant> };
const ends: Array<() => void> = [];

const list = () => [[bound.id, { trigger_description: new Variant("s", label) }]];
const respond = (requestPath: string, status: number, results: object) => bus.signal(owner, requestPath, "org.freedesktop.portal.Request", "Response", "ua{sv}", [status, results]);
const answerUser = () => respond(bound.path, bindStatus, { shortcuts: new Variant("a(sa{sv})", list()) });
const activate = (id = bound.id, from = session, sender = owner) => bus.signal(sender, ROOT, SHORTCUTS, "Activated", "osta{sv}", [from, id, 1n, {}]);
const made = (member: string) => bus.calls.filter((call) => call.member === member);

function answer(message: FakeMessage): FakeAnswer | undefined {
  const done = { signature: "", body: [] };
  switch (message.member) {
    case "Register": return register;
    case "GetNameOwner": return { signature: "s", body: [owner] };
    case "Get": return { signature: "v", body: [new Variant("u", version)] };
    case "RequestName": return { signature: "u", body: [nameReply] };
    case "ConfigureShortcuts": return done;
  }
  const options = message.body.at(-1) as Record<string, Variant<string>>;
  const requestPath = `${ROOT}/request/1_1/${options?.handle_token?.value}`;
  if (message.member === "CreateSession") {
    session = `${ROOT}/session/${foreign ? "9_9" : "1_1"}/${options.session_handle_token!.value}`;
    respond(requestPath, 0, { session_handle: new Variant("s", session) });
  } else if (message.member === "BindShortcuts") {
    const [[id, about]] = message.body[1] as [[string, Record<string, Variant>]];
    bound = { path: requestPath, id, about };
    if (autoBind) answerUser();
  } else return undefined;
  return { signature: "o", body: [requestPath] };
}

beforeEach(async () => {
  folder = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "sk-keys-")));
  [owner, version, bindStatus, autoBind, label, register, nameReply, foreign] = [OWNER, 2, 0, true, "Ctrl+Shift+2", { signature: "", body: [] }, 1, false];
  bus = await startFakeBus(folder, answer);
  vi.stubEnv("DBUS_SESSION_BUS_ADDRESS", bus.address);
  for (const name of ["FLATPAK_ID", "SNAP", "NIRI_SOCKET", "NIRI_CONFIG", "XDG_CONFIG_HOME"]) vi.stubEnv(name, "");
  vi.stubEnv("XDG_CURRENT_DESKTOP", "KDE");
});
afterEach(async () => {
  for (const end of ends.splice(0)) end();
  await bus.close();
  vi.unstubAllEnvs();
  fs.rmSync(folder, { recursive: true, force: true });
});

function start(hyprland = false, trigger = "CTRL+SHIFT+2") {
  const press = vi.fn();
  const changed = vi.fn();
  const log = vi.fn();
  const portal = new PortalShortcut(APP, trigger, press, changed, log, hyprland);
  ends.push(portal.close);
  return { portal, press, changed, log };
}

it("writes the keys as the XDG specification does", () => {
  for (const [keys, trigger] of [["Control+Shift+Digit2", "CTRL+SHIFT+2"], ["Alt+Meta+KeyS", "ALT+LOGO+s"], ["Control+F12", "CTRL+F12"], ["Control+KeyF", "CTRL+f"], ["Control+PageUp", "CTRL+Page_Up"], ["Control+Quote", "CTRL+apostrophe"]] as const)
    expect(portalTrigger(keys)).toBe(trigger);
});

it("is ready only after the user agrees, and with the keys that the desktop gave", async () => {
  autoBind = false;
  label = "Ctrl+Shift+7";
  const { portal, press } = start();
  await vi.waitFor(() => expect(made("BindShortcuts")).toHaveLength(1));
  expect(portal.state.status).toBe("waiting");
  answerUser();
  await portal.ready;
  expect(portal.state).toEqual({ status: "ready", label: "Ctrl+Shift+7", canRetry: true });
  expect(bound.about).toEqual({ description: new Variant("s", "Capture a window"), preferred_trigger: new Variant("s", "CTRL+SHIFT+2") });
  activate("wrong");
  activate(bound.id, `${ROOT}/session/9_9/other`);
  activate(bound.id, session, ":1.999");
  activate();
  await vi.waitFor(() => expect(press).toHaveBeenCalled());
  expect(press).toHaveBeenCalledOnce();
});

it("keeps one id for the same keys, and takes another for other keys", async () => {
  const ids: string[] = [];
  for (const trigger of ["CTRL+SHIFT+2", "CTRL+SHIFT+2", "CTRL+SHIFT+8"]) {
    const { portal } = start(false, trigger);
    await portal.ready;
    ids.push(bound.id);
    portal.close();
    await vi.waitFor(() => expect(bus.open()).toBe(0));
  }
  expect(ids[0]).toBe(ids[1]);
  expect(ids[2]).not.toBe(ids[0]);
  expect(made("Close").map((call) => call.interface)).toEqual(Array(3).fill("org.freedesktop.portal.Session"));
});

it("opens the permissions of the desktop after a refusal", async () => {
  bindStatus = 1;
  const { portal, press } = start();
  await portal.ready;
  expect(portal.state).toEqual({ status: "denied", canRetry: true });
  activate();
  await portal.configure();
  expect(made("ConfigureShortcuts")[0]!.body[0]).toBe(session);
  expect(press).not.toHaveBeenCalled();
});

it("has no permissions to open in an old portal, until the session is gone", async () => {
  version = 1;
  const { portal } = start();
  await portal.ready;
  expect(portal.state).toMatchObject({ status: "ready", canRetry: false });
  bus.signal(owner, ROOT, SHORTCUTS, "ShortcutsChanged", "oa(sa{sv})", [session, []]);
  await vi.waitFor(() => expect(portal.state).toEqual({ status: "unassigned", canRetry: false }));
  bus.signal(owner, session, "org.freedesktop.portal.Session", "Closed", "", []);
  await vi.waitFor(() => expect(portal.state).toEqual({ status: "closed", canRetry: true }));
  expect(portal.hasSession).toBe(false);
});

it("gives Hyprland an action without keys", async () => {
  label = "";
  const { portal, press } = start(true);
  expect(portal.state.status).toBe("connecting");
  await portal.ready;
  expect(portal.state).toEqual({ status: "managed", canRetry: false });
  expect(bound.id).toBe("capture-window");
  expect(bound.about).toEqual({ description: new Variant("s", "Capture a window") });
  activate();
  await vi.waitFor(() => expect(press).toHaveBeenCalledOnce());
});

it("asks again when the portal starts again", async () => {
  const { portal, press, changed } = start();
  await portal.ready;
  changed.mockClear();
  const change = (from: string, to: string) => bus.signal("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameOwnerChanged", "sss", ["org.freedesktop.portal.Desktop", from, to]);
  change(OWNER, "");
  owner = ":1.60";
  change("", owner);
  await vi.waitFor(() => expect(made("BindShortcuts")).toHaveLength(2));
  await vi.waitFor(() => expect(portal.state.status).toBe("ready"));
  activate();
  await vi.waitFor(() => expect(press).toHaveBeenCalledOnce());
});

it("works without the registry of new portals, and stops at a refusal or at the session of another app", async () => {
  register = { error: "org.freedesktop.DBus.Error.UnknownMethod" };
  const old = start();
  await old.portal.ready;
  expect(old.portal.state.status).toBe("ready");
  old.portal.close();
  await vi.waitFor(() => expect(bus.open()).toBe(0));
  register = { error: "org.freedesktop.portal.Error.NotAllowed" };
  const before = made("CreateSession").length;
  const denied = start();
  await denied.portal.ready;
  expect(denied.portal.state).toEqual({ status: "failed", canRetry: true });
  expect(made("CreateSession")).toHaveLength(before);
  await vi.waitFor(() => expect(bus.open()).toBe(0));
  register = { signature: "", body: [] };
  foreign = true;
  const other = start();
  await other.portal.ready;
  expect(other.portal.state.status).toBe("failed");
  expect(made("BindShortcuts")).toHaveLength(1);
});

it("takes the call of niri, without arguments", async () => {
  const press = vi.fn();
  const lost = vi.fn();
  const stop = await startNiriEndpoint(APP, press, lost);
  expect(made("RequestName")[0]!.body).toEqual([`${APP}.SnapShot`, 4]);
  const call = (member: string, signature?: string, body?: unknown[]) => bus.call("/com/skynet/SnapShot", "com.skynet.SnapShot", member, signature, body);
  expect((await call("Capture")).type).toBe(2);
  expect(press).toHaveBeenCalledOnce();
  expect(await call("Capture", "s", ["x"])).toMatchObject({ type: 3, errorName: "org.freedesktop.DBus.Error.InvalidArgs" });
  expect((await call("Other")).type).toBe(3);
  expect(press).toHaveBeenCalledOnce();
  stop();
  await vi.waitFor(() => expect(bus.open()).toBe(0));
  expect(lost).not.toHaveBeenCalled();
  nameReply = 3;
  await expect(startNiriEndpoint(APP, press, lost)).rejects.toThrow("another Skynet");
  await vi.waitFor(() => expect(bus.open()).toBe(0));
});

it("shows the state of the portal, and asks again when its session is gone", async () => {
  const keys = new LinuxShortcut(APP, folder, vi.fn(), vi.fn());
  expect(await keys.view()).toEqual({ desktop: "portal", status: "off", canRetry: false });
  register = { error: "org.freedesktop.portal.Error.NotAllowed" };
  const release = keys.hold("Control+Shift+Digit2", vi.fn());
  ends.push(release);
  await vi.waitFor(async () => expect((await keys.view()).status).toBe("failed"));
  register = { signature: "", body: [] };
  await keys.retry();
  await vi.waitFor(async () => expect(await keys.view()).toEqual({ desktop: "portal", status: "ready", label, canRetry: true }));
  await keys.retry();
  expect(made("ConfigureShortcuts")).toHaveLength(1);
  await expect(keys.preview({ operation: "install" })).rejects.toThrow("file-kind");
  release();
  expect((await keys.view()).status).toBe("off");
  await vi.waitFor(() => expect(bus.open()).toBe(0));
});

it("names the config of Hyprland, and says when the bus is not there", async () => {
  vi.stubEnv("XDG_CURRENT_DESKTOP", "Hyprland");
  const keys = new LinuxShortcut(APP, folder, vi.fn(), vi.fn());
  ends.push(keys.hold("Control+Shift+Digit2", vi.fn()));
  await vi.waitFor(async () => expect(await keys.view()).toEqual({ desktop: "hyprland", status: "managed", canRetry: false, path: path.join(folder, ".config/hypr/hyprland.conf"), binding: `bind = CTRL SHIFT, 2, global, ${APP}:capture-window` }));
  vi.stubEnv("DBUS_SESSION_BUS_ADDRESS", "nonsense");
  ends.push(keys.hold("Control+Shift+Digit2", vi.fn()));
  await vi.waitFor(async () => expect((await keys.view()).status).toBe("failed"));
});

it("starts the endpoint for niri, and ends one that starts too late", async () => {
  vi.stubEnv("XDG_CURRENT_DESKTOP", "niri");
  vi.stubEnv("NIRI_SOCKET", path.join(folder, "no-niri"));
  const press = vi.fn();
  const keys = new LinuxShortcut(APP, folder, vi.fn(), vi.fn());
  keys.hold("Control+Shift+Digit2", press)();
  await vi.waitFor(() => expect(made("RequestName")).toHaveLength(1));
  await vi.waitFor(() => expect(bus.open()).toBe(0));
  expect((await keys.view()).status).toBe("off");
  ends.push(keys.hold("Control+Shift+Digit2", press));
  await vi.waitFor(async () => expect((await keys.view()).status).toBe("managed"));
  await bus.call("/com/skynet/SnapShot", "com.skynet.SnapShot", "Capture");
  expect(press).toHaveBeenCalledOnce();
  // The press is the proof that the config holds the keys. A change of the config needs a new one.
  expect((await keys.view()).status).toBe("ready");
  const apply = vi.spyOn(CaptureShortcutConfig.prototype, "apply").mockResolvedValueOnce({ backupPath: null, reloadFailed: false });
  await keys.apply("same");
  expect((await keys.view()).status).toBe("ready");
  apply.mockResolvedValueOnce({ backupPath: "/backup", reloadFailed: false });
  await keys.apply("new");
  expect((await keys.view()).status).toBe("managed");
  apply.mockRestore();
  bus.drop();
  await vi.waitFor(async () => expect((await keys.view()).status).toBe("closed"));
});
