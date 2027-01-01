import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const electron = vi.hoisted(() => ({
  app: { isPackaged: true, name: "Skynet", getVersion: () => "1.2.3", quit: vi.fn() },
  autoUpdater: { on: vi.fn(), setFeedURL: vi.fn(), checkForUpdates: vi.fn(), quitAndInstall: vi.fn() },
  dialog: { showErrorBox: vi.fn(), showMessageBox: vi.fn(async () => ({ response: 1 })) },
  Menu: { buildFromTemplate: vi.fn((template: unknown) => template), setApplicationMenu: vi.fn() },
  net: { fetch: vi.fn<(url: string) => Promise<Response>>() },
}));
vi.mock("electron", () => electron);
const pinned = vi.hoisted(() => ({ ed25519PublicKey: "" }));
vi.mock("../update-key.json", () => ({ default: pinned }));

const { currentUpdate, downloadUpdate, installAtQuit, installUpdate, onInstallQuit, removeUpdateDownload, setUpdateChannel, startUpdater } = await import("../src/main/updater");

const FILE = Buffer.from("the new app");
const SHA512 = crypto.createHash("sha512").update(FILE).digest("base64");
const { publicKey, privateKey } = crypto.generateKeyPairSync("ed25519");
/** A feed answer with the signature of the release key. */
const signed = (name: string, sha512: string) => ({
  name,
  sha512,
  signature: crypto.sign(null, Buffer.from(`skynet-update\nlinux-appimage\n${name}\n${sha512}\nnull`), privateKey).toString("base64"),
});
let dir = "";
let appImage = "";

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-install-"));
  appImage = path.join(dir, "Skynet.AppImage");
  fs.writeFileSync(appImage, "the old app");
  vi.stubEnv("APPIMAGE", appImage);
  vi.stubEnv("SKYNET_DESKTOP_NO_UPDATE", "");
  vi.clearAllMocks();
  pinned.ed25519PublicKey = publicKey.export({ format: "der", type: "spki" }).toString("base64");
});
afterEach(() => {
  removeUpdateDownload();
  vi.unstubAllEnvs();
  fs.rmSync(dir, { recursive: true, force: true });
});

/** Start the Linux app, and download the build that the feed offers. */
async function download(sha512 = SHA512): Promise<string> {
  electron.net.fetch.mockImplementation(async (url) =>
    url.includes("/api/desktop/linux-appimage/") ? Response.json({ url: "https://files.example.test/new", ...signed("1.2.4", sha512) }) : new Response(FILE),
  );
  await startUpdater(() => {}, dir, () => {}, "linux", undefined, path.join(dir, "channel"));
  await vi.waitFor(() => expect(currentUpdate()?.state.kind).toBe("available"));
  const mkdtemp = vi.spyOn(fs, "mkdtempSync");
  downloadUpdate();
  await vi.waitFor(() => expect(mkdtemp).toHaveBeenCalled());
  const folder = String(mkdtemp.mock.results[0].value);
  mkdtemp.mockRestore();
  return folder;
}
const helpLabels = () => (electron.Menu.setApplicationMenu.mock.lastCall![0] as { submenu: { label?: string }[] }[])[4].submenu.map((item) => item.label);

it("asks its own feed, and installs only at the quit that the user asked for", async () => {
  const beforeQuit = vi.fn();
  onInstallQuit(beforeQuit);
  const folder = await download();
  expect(electron.net.fetch.mock.calls[0][0]).toBe(`https://api.skynetml.com/api/desktop/linux-appimage/${process.arch}/update?version=1.2.3`);
  await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "ready", version: "1.2.4" }));
  expect(helpLabels()).toEqual(["Restart to Update", "Check for Updates…", undefined, "About Skynet"]);
  expect(electron.autoUpdater.checkForUpdates).not.toHaveBeenCalled();
  expect(await installAtQuit(() => {})).toBe("none");
  expect(fs.readFileSync(appImage, "utf8")).toBe("the old app");

  installUpdate();
  expect(beforeQuit).toHaveBeenCalledOnce();
  expect(electron.app.quit).toHaveBeenCalledOnce();
  expect(electron.autoUpdater.quitAndInstall).not.toHaveBeenCalled();
  // The shutdown removes downloads before the services stop, and this one is still needed.
  removeUpdateDownload();
  expect(await installAtQuit(() => {})).toEqual({ program: appImage });
  expect(fs.readFileSync(appImage, "utf8")).toBe("the new app");
  expect(fs.existsSync(folder)).toBe(false);
});

it("removes a file with another digest, and does not install it", async () => {
  const folder = await download("A".repeat(86) + "==");
  await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "failed", version: "1.2.4", step: "download" }));
  expect(fs.existsSync(folder)).toBe(false);
  installUpdate();
  expect(electron.app.quit).not.toHaveBeenCalled();
});

it("removes a ready file at a normal quit, without an installation", async () => {
  const folder = await download();
  await vi.waitFor(() => expect(currentUpdate()?.state.kind).toBe("ready"));
  removeUpdateDownload();
  expect(fs.existsSync(folder)).toBe(false);
  expect(await installAtQuit(() => {})).toBe("none");
});

it("drops a ready file when the user chooses another channel, and asks that channel", async () => {
  const folder = await download();
  await vi.waitFor(() => expect(currentUpdate()?.state.kind).toBe("ready"));
  electron.net.fetch.mockClear();
  electron.net.fetch.mockImplementation(async () => new Response(null, { status: 204 }));
  setUpdateChannel("preview");
  await vi.waitFor(() => expect(currentUpdate()).toMatchObject({ state: { kind: "current" }, channel: "preview", checkedAt: expect.any(Number) }));
  expect(electron.net.fetch.mock.calls.map(([url]) => url)).toEqual([expect.stringContaining("channel=preview")]);
  expect(fs.existsSync(folder)).toBe(false);
  expect(helpLabels()).not.toContain("Restart to Update");
  installUpdate();
  expect(electron.app.quit).not.toHaveBeenCalled();
  expect(await installAtQuit(() => {})).toBe("none");
});

it("removes at the start only its own old installers, and not those of another app", async () => {
  vi.stubEnv("TMPDIR", dir);
  vi.stubEnv("TEMP", dir);
  const folders = { Skynet: "", "Skynet Staging": "" };
  for (const name of Object.keys(folders) as (keyof typeof folders)[]) {
    electron.app.name = name;
    folders[name] = await download();
    expect(path.dirname(folders[name])).toBe(dir);
    await vi.waitFor(() => expect(currentUpdate()?.state.kind).toBe("ready"));
  }
  await startUpdater(() => {}, dir, () => {}, "win32");
  electron.app.name = "Skynet";
  expect(fs.existsSync(folders["Skynet Staging"])).toBe(false);
  expect(fs.existsSync(folders.Skynet)).toBe(true);
  await startUpdater(() => {}, dir, () => {}, "win32");
  expect(fs.existsSync(folders.Skynet)).toBe(false);
});

it("says that the installation failed, and opens the old app again", async () => {
  const folder = await download();
  await vi.waitFor(() => expect(currentUpdate()?.state.kind).toBe("ready"));
  installUpdate();
  fs.rmSync(path.join(folder, "update.AppImage"));
  expect(await installAtQuit(() => {})).toEqual({ program: null });
  expect(electron.dialog.showErrorBox).toHaveBeenCalledOnce();
  expect(fs.readFileSync(appImage, "utf8")).toBe("the old app");
});

it.each([
  ["a build without a signature", { name: "1.2.4", sha512: SHA512 }],
  ["a build with a wrong signature", { ...signed("1.2.4", SHA512), signature: "A".repeat(86) + "==" }],
  ["an old signed build", signed("1.2.2", SHA512)],
  ["an old signed build with a new number", { ...signed("1.2.2", SHA512), name: "1.2.4" }],
])("does not offer %s", async (_what, answer) => {
  electron.net.fetch.mockImplementation(async () => Response.json({ url: "https://files.example.test/new", ...answer }));
  await startUpdater(() => {}, dir, () => {}, "linux");
  await vi.waitFor(() => expect(currentUpdate()?.state).toEqual({ kind: "failed", version: null, step: "check" }));
  downloadUpdate();
  expect(electron.net.fetch).toHaveBeenCalledOnce();
});

it("asks no feed without a key, and Help opens the download page", async () => {
  pinned.ed25519PublicKey = "";
  await startUpdater(() => {}, dir, () => {}, "linux");
  expect(electron.net.fetch).not.toHaveBeenCalled();
  expect(currentUpdate()).toBeNull();
  expect(helpLabels()[0]).toBe("Download the Newest Version…");
});
