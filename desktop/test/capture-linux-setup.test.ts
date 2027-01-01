import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { Variant } from "dbus-next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GNOME_UUID } from "../src/main/capture-linux-gnome-setup";
import { EXTENSION, EXTENSION_PATH } from "../src/main/capture-linux-session";
import { captureSetup } from "../src/main/capture-linux-setup";
import { linuxDesktopName } from "../src/main/platform/linux";
import { type FakeAnswer, type FakeBus, startFakeBus } from "./fake-bus";

const EXTENSION_FILES = path.join(__dirname, "..", "gnome-extension");
let folder: string;
let bus: FakeBus;
let shell: { version: string; allowed: boolean; info: Record<string, Variant>; done: boolean; portal: number };
let paths: { resources: string; dataHome: string };
const installed = () => path.join(paths.dataHome, "gnome-shell", "extensions", GNOME_UUID);
const setup = (action?: unknown) => captureSetup("skynet", paths, action);
const members = () => bus.calls.map(({ member }) => member);
const loaded = (state: number, version = 1, error = "") => ({ state: new Variant("d", state), version: new Variant("d", version), error: new Variant("s", error) });
/** Give the bundled extension another version. */
function bundleVersion(version: number) {
  const file = path.join(paths.resources, "gnome-extension", "metadata.json");
  fs.writeFileSync(file, JSON.stringify({ ...(JSON.parse(fs.readFileSync(file, "utf8")) as object), version }));
}

beforeEach(async () => {
  folder = fs.mkdtempSync(path.join(os.tmpdir(), "sk-gnome-"));
  paths = { resources: path.join(folder, "app"), dataHome: path.join(folder, "data") };
  fs.cpSync(EXTENSION_FILES, path.join(paths.resources, "gnome-extension"), { recursive: true });
  shell = { version: "48.2", allowed: true, info: {}, done: true, portal: 0 };
  bus = await startFakeBus(folder, ({ member, body }): FakeAnswer | undefined => {
    if (member === "GetAll" && body[0] === "org.gnome.Shell.Extensions") return { signature: "a{sv}", body: [{ ShellVersion: new Variant("s", shell.version), UserExtensionsEnabled: new Variant("b", shell.allowed) }] };
    if (member === "GetAll" && body[0] === "org.freedesktop.portal.Screenshot" && shell.portal) return { signature: "a{sv}", body: [{ version: new Variant("u", shell.portal), AvailableTargets: new Variant("u", 15) }] };
    if (member === "GetExtensionInfo") return { signature: "a{sv}", body: [shell.info] };
    if (member === "EnableExtension" || member === "DisableExtension") return { signature: "b", body: [shell.done] };
    return undefined;
  });
  for (const name of ["FLATPAK_ID", "SNAP", "NIRI_SOCKET"]) vi.stubEnv(name, undefined);
  vi.stubEnv("DBUS_SESSION_BUS_ADDRESS", bus.address);
  vi.stubEnv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME");
});
afterEach(async () => {
  vi.unstubAllEnvs();
  await bus.close();
  fs.rmSync(folder, { recursive: true, force: true });
});

describe("the extension of GNOME", () => {
  it("installs only after the user asks, and then waits for the next sign-in", async () => {
    expect(await setup()).toEqual({ kind: "gnome", status: "not-installed" });
    expect(fs.existsSync(paths.dataHome)).toBe(false);
    expect(await setup("install")).toEqual({ kind: "gnome", status: "restart-required" });
    for (const name of fs.readdirSync(EXTENSION_FILES)) expect(fs.readFileSync(path.join(installed(), name))).toEqual(fs.readFileSync(path.join(EXTENSION_FILES, name)));
    expect(fs.readdirSync(path.dirname(installed()))).toEqual([GNOME_UUID]);
    expect(members()).not.toContain("EnableExtension");
  });

  it("updates an old copy, and keeps that copy", async () => {
    await setup("install");
    shell.info = loaded(1);
    bundleVersion(2);
    expect(await setup()).toMatchObject({ status: "update-required" });
    expect(await setup("install")).toMatchObject({ status: "restart-required" });
    const backups = path.join(paths.dataHome, "skynet", "extension-backups");
    const [backup] = fs.readdirSync(backups);
    expect(JSON.parse(fs.readFileSync(path.join(backups, backup!, GNOME_UUID, "metadata.json"), "utf8"))).toMatchObject({ version: 1 });
  });

  it.each([["not JSON", "{"], ["for another extension", '{"uuid":"other@example.test","version":9,"shell-version":[]}'], ["gone", null]])("repairs a copy with metadata that is %s, and keeps that copy", async (_, text) => {
    await setup("install");
    const file = path.join(installed(), "metadata.json");
    if (text === null) fs.rmSync(file);
    else fs.writeFileSync(file, text);
    expect(await setup()).toEqual({ kind: "gnome", status: text === null ? "not-installed" : "update-required" });
    expect(await setup("install")).toEqual({ kind: "gnome", status: "restart-required" });
    expect(fs.readdirSync(path.join(paths.dataHome, "skynet", "extension-backups"))).toHaveLength(1);
  });

  it("replaces no newer copy and no link", async () => {
    await setup("install");
    shell.info = loaded(1);
    bundleVersion(0);
    await expect(setup("install")).rejects.toThrow("cannot be installed");
    fs.rmSync(installed(), { recursive: true });
    shell.info = {};
    fs.symlinkSync(path.join(folder, "nowhere"), installed());
    await expect(setup("install")).rejects.toThrow("not a plain folder");
    expect(fs.lstatSync(installed()).isSymbolicLink()).toBe(true);
  });

  it("turns on and off, and tells when GNOME does not do it", async () => {
    await setup("install");
    shell.info = loaded(2);
    expect(await setup()).toMatchObject({ status: "disabled" });
    await setup("enable");
    shell.info = loaded(1);
    expect(await setup()).toMatchObject({ status: "ready" });
    await setup("disable");
    expect(bus.calls.filter(({ member }) => /able/.test(member)).map(({ member, body }) => [member, body[0]])).toEqual([["EnableExtension", GNOME_UUID], ["DisableExtension", GNOME_UUID]]);
    shell.done = false;
    await expect(setup("disable")).rejects.toThrow("did not load");
  });

  it("says why it cannot work", async () => {
    await setup("install");
    shell.info = loaded(3, 1, "a fault in line 4");
    expect(await setup()).toEqual({ kind: "gnome", status: "error", detail: "a fault in line 4" });
    shell.allowed = false;
    expect(await setup()).toMatchObject({ status: "extensions-disabled" });
    shell.version = "44.9";
    expect(await setup()).toMatchObject({ status: "unsupported" });
  });
});

it("needs nothing where the portal takes the window in front, or where no step exists", async () => {
  shell.portal = 3;
  expect(await setup("install")).toBeNull();
  expect(fs.existsSync(paths.dataHome)).toBe(false);
  vi.stubEnv("XDG_CURRENT_DESKTOP", "sway");
  expect(await setup()).toBeNull();
});

it("gives the state of the helper on Hyprland", async () => {
  vi.stubEnv("XDG_CURRENT_DESKTOP", "Hyprland");
  expect(await setup()).toEqual({ kind: "hyprland", status: "missing" });
});

describe("the code inside GNOME", () => {
  const load = (name: string) => import(path.join(EXTENSION_FILES, name)) as Promise<Record<string, any>>;

  it("has the names that the app uses", async () => {
    const extension = fs.readFileSync(path.join(EXTENSION_FILES, "extension.js"), "utf8");
    expect(extension).toContain(`"${EXTENSION}"`);
    expect(extension).toContain(`"${EXTENSION_PATH}"`);
    expect(JSON.parse(fs.readFileSync(path.join(EXTENSION_FILES, "metadata.json"), "utf8"))).toMatchObject({ uuid: GNOME_UUID });
    const { CLIENT_NAMES } = await load("captureService.js");
    expect(CLIENT_NAMES).toEqual([null, "staging"].map((stamp) => `${path.basename(linuxDesktopName(stamp), ".desktop")}.SnapShot`));
  });

  it("gives a picture only to Skynet, and none after the screen locks", async () => {
    const { CaptureService } = await load("captureService.js");
    let open = true;
    const takeSnapshot = vi.fn(async () => ({ png: "x" }));
    const service = new CaptureService({ getNameOwner: async (name: string) => (name === "skynet.SnapShot" ? ":1.5" : ""), isAvailable: () => open, takeSnapshot });
    await expect(service.capture(":1.6")).rejects.toThrow("Only Skynet");
    expect(takeSnapshot).not.toHaveBeenCalled();
    expect(await service.capture(":1.5")).toEqual({ png: "x" });
    takeSnapshot.mockImplementation(async () => {
      open = false;
      return { png: "x" };
    });
    await expect(service.capture(":1.5")).rejects.toThrow("unavailable");
  });

  it("brings only a window of the asking process to the front", async () => {
    const { findCaptureDestination } = await load("feedbackGeometry.js");
    const window = (pid: number, title: string) => ({ get_pid: () => pid, get_title: () => title });
    const [other, own, second] = [window(1, "Skynet"), window(2, "Skynet"), window(2, "Chat")];
    expect(findCaptureDestination([other, own, second], 2, "Skynet")).toBe(own);
    expect(findCaptureDestination([other], 2, "Skynet")).toBeUndefined();
  });
});
