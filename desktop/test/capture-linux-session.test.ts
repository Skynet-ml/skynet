import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { Variant } from "dbus-next";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { captureLinuxWindow, EXTENSION } from "../src/main/capture-linux-session";
import { BusConnection } from "../src/main/linux-session";
import { CaptureSetupNeeded } from "../src/main/screen-capture";
import { type FakeAnswer, type FakeBus, type FakeMessage, startFakeBus } from "./fake-bus";

const PNG = Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), Buffer.from("picture")]);
const WINDOW = { title: "Plan", appName: "Editor", processId: 42, bounds: { x: 10, y: 20, width: 800, height: 400 } };

let folder: string;
let bus: FakeBus;
let answers: Record<string, FakeAnswer | ((message: FakeMessage) => FakeAnswer)>;
const properties = (values: Record<string, Variant>): FakeAnswer => ({ signature: "a{sv}", body: [values] });
const capture = (effects = { flash: true, animate: true }) => captureLinuxWindow("skynet", effects, { resources: path.join(folder, "app"), dataHome: path.join(folder, "data") });
const members = () => bus.calls.map(({ member }) => member);

beforeEach(async () => {
  folder = fs.mkdtempSync(path.join(os.tmpdir(), "sk-bus-"));
  answers = {};
  bus = await startFakeBus(folder, (message) => {
    const found = answers[message.member === "GetAll" ? `GetAll ${String(message.body[0])}` : message.member];
    return typeof found === "function" ? found(message) : found;
  });
  for (const name of ["FLATPAK_ID", "SNAP", "NIRI_SOCKET"]) vi.stubEnv(name, undefined);
  vi.stubEnv("DBUS_SESSION_BUS_ADDRESS", bus.address);
  vi.stubEnv("XDG_CURRENT_DESKTOP", "GNOME");
});
afterEach(async () => {
  vi.unstubAllEnvs();
  await bus.close();
  fs.rmSync(folder, { recursive: true, force: true });
});

/** A portal that can take the window in front, and answers with `status` before or after its own reply. */
function portal(status: number, early: boolean) {
  const file = path.join(folder, "shot.png");
  fs.writeFileSync(file, PNG);
  answers["GetAll org.freedesktop.portal.Screenshot"] = properties({ version: new Variant("u", 3), AvailableTargets: new Variant("u", 15) });
  answers.Register = { signature: "", body: [] };
  answers.GetNameOwner = { signature: "s", body: [":1.99"] };
  answers.Screenshot = (message) => {
    const options = message.body[1] as Record<string, Variant>;
    expect([options.interactive!.value, options.target!.value]).toEqual([false, 8]);
    const handle = `/org/freedesktop/portal/desktop/request/1_1/${String(options.handle_token!.value)}`;
    const send = () => bus.signal(":1.99", handle, "org.freedesktop.portal.Request", "Response", "ua{sv}", [status, { uri: new Variant("s", `file://${file}`) }]);
    if (early) send();
    else setTimeout(send, 20);
    return { signature: "o", body: [handle] };
  };
  return file;
}

it.each([true, false])("takes the window in front from the portal, without a picker (answer first: %s)", async (early) => {
  const file = portal(0, early);
  const shot = await capture();
  expect(shot?.png.equals(PNG)).toBe(true);
  expect(shot?.window).toBeUndefined();
  expect(fs.existsSync(file)).toBe(true);
  expect(bus.calls.find(({ member }) => member === "Register")?.body[0]).toBe("skynet");
  await vi.waitFor(() => expect(bus.open()).toBe(0));
});

it("fails, and does not open the picker, when the portal refuses", async () => {
  portal(1, false);
  await expect(capture()).rejects.toThrow("did not allow");
});

it("gives way to the picker when the desktop has no way", async () => {
  expect(await capture()).toBeNull();
  answers["GetAll org.freedesktop.portal.Screenshot"] = properties({ version: new Variant("u", 2) });
  expect(await capture()).toBeNull();
  await vi.waitFor(() => expect(bus.open()).toBe(0));
});

it("takes the picture from the extension of GNOME, and lets it draw the effects", async () => {
  answers[`GetAll ${EXTENSION}`] = properties({ Version: new Variant("u", 2) });
  answers.RequestName = { signature: "u", body: [1] };
  answers.CaptureWithFeedback = { signature: "aysb", body: [PNG, JSON.stringify(WINDOW), true] };
  answers.Activate = answers.Animate = { signature: "", body: [] };
  const shot = await capture({ flash: false, animate: true });
  expect(shot?.png.equals(PNG)).toBe(true);
  expect(shot?.window).toMatchObject({ pid: 42, app: "Editor", title: "Plan", bounds: WINDOW.bounds, placeKnown: true });
  expect(shot?.feedback?.animationStarted).toBe(true);
  expect(bus.calls.find(({ member }) => member === "RequestName")?.body[0]).toBe("skynet.SnapShot");
  expect(bus.calls.find(({ member }) => member === "CaptureWithFeedback")?.body).toEqual([false, true]);
  expect(bus.open()).toBe(1);
  await shot!.feedback!.activate("Skynet");
  await shot!.feedback!.animateTo({ x: 0.1, y: 0.2, width: 0.3, height: 0.4 });
  await shot!.feedback!.complete();
  expect(members().slice(-2)).toEqual(["Activate", "Animate"]);
  expect(bus.calls.at(-1)?.body).toEqual([0.1, 0.2, 0.3, 0.4]);
  await vi.waitFor(() => expect(bus.open()).toBe(0));
});

it("refuses a second Skynet and a window that the extension does not describe", async () => {
  answers[`GetAll ${EXTENSION}`] = properties({ Version: new Variant("u", 2) });
  answers.RequestName = { signature: "u", body: [3] };
  await expect(capture()).rejects.toThrow("another Skynet");
  answers.RequestName = { signature: "u", body: [1] };
  answers.CaptureWithFeedback = { signature: "aysb", body: [PNG, JSON.stringify({ ...WINDOW, bounds: { x: 0, y: 0, width: 0, height: 1 } }), true] };
  await expect(capture()).rejects.toThrow("described no window");
  await vi.waitFor(() => expect(bus.open()).toBe(0));
});

it("asks for a step in Settings on KDE without its helper", async () => {
  vi.stubEnv("XDG_CURRENT_DESKTOP", "KDE");
  answers["GetAll org.kde.KWin.ScreenShot2"] = properties({ Version: new Variant("u", 4) });
  // A build without the helper has no step for the user, so the picker opens.
  expect(await capture()).toBeNull();
  const helper = path.join(folder, "app", "engine", "kde-capture", "t3-kde-snap-shot");
  fs.mkdirSync(path.dirname(helper), { recursive: true });
  fs.writeFileSync(helper, "", { mode: 0o755 });
  await expect(capture()).rejects.toBeInstanceOf(CaptureSetupNeeded);
  expect(members()).not.toContain("Register");
});

it("ends a question that nobody answers", async () => {
  answers.Ask = null;
  const connection = new BusConnection();
  await expect(connection.call({ destination: "a.b", path: "/a", interface: "a.b", member: "Ask" }, 50)).rejects.toThrow("in time");
  connection.close();
});
