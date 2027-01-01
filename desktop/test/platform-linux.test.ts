import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect, it, vi } from "vitest";
import { linuxDesktopName, installedProgram, NO_SANDBOX_TEXT, relaunchCommand, runsWithoutSandbox, stopWithoutSandbox, userDataFolder, userUnitFolder, withoutAppImage } from "../src/main/platform/linux";
import { buildChildEnv, fallbackPath } from "../src/main/shell-env";

const APPIMAGE = { APPIMAGE: "/home/u/App.AppImage", APPDIR: "/tmp/.mount_x/", ARGV0: "App", OWD: "/home/u" };

it("names the AppImage as the program, not the mount", () => {
  expect(installedProgram(APPIMAGE, "/tmp/.mount_x/app")).toBe("/home/u/App.AppImage");
  expect(installedProgram({}, "/opt/App/app")).toBe("/opt/App/app");
  expect(installedProgram({ APPIMAGE: "App.AppImage" }, "/opt/App/app")).toBe("/opt/App/app");
});

it("takes the mount out of the environment of a child, and nothing else", () => {
  const env = { ...APPIMAGE, PATH: "/tmp/.mount_x:/tmp/.mount_x/usr/bin:/usr/bin:/tmp/.mount_xy", LD_LIBRARY_PATH: "/tmp/.mount_x/usr/lib;", XDG_DATA_DIRS: "/usr/share", HOME: "/home/u" };
  expect(withoutAppImage(env)).toEqual({ PATH: "/usr/bin:/tmp/.mount_xy", XDG_DATA_DIRS: "/usr/share", HOME: "/home/u" });
  expect(env.APPIMAGE).toBe("/home/u/App.AppImage");
  const plain = { PATH: "/usr/bin", APPDIR: undefined };
  expect(withoutAppImage(plain)).toEqual(plain);
  expect(buildChildEnv({ ...APPIMAGE, XDG_DATA_DIRS: "/tmp/.mount_x/share:/usr/share" }, {}, "linux")).toEqual({ XDG_DATA_DIRS: "/usr/share" });
});

it("starts the AppImage again with each argument as it is", () => {
  expect(relaunchCommand(["a"], {})).toEqual({ args: ["a"] });
  const again = relaunchCommand(["a b", "$(id)"], { APPIMAGE: "/bin/echo" });
  expect(execFileSync(again.execPath!, again.args, { encoding: "utf8" })).toBe("a b $(id)\n");
});

it("follows the XDG folders, and ignores a relative one", () => {
  expect(userUnitFolder({}, "/home/u")).toBe("/home/u/.config/systemd/user");
  expect(userUnitFolder({ XDG_CONFIG_HOME: "/cfg" }, "/home/u")).toBe("/cfg/systemd/user");
  expect(userDataFolder({ XDG_DATA_HOME: "share" }, "/home/u")).toBe("/home/u/.local/share");
  expect(fallbackPath("/home/u", "linux")).not.toContain("/opt/homebrew");
});

it("names the desktop entry that the package installs", () => {
  expect(linuxDesktopName("staging\n")).toBe("skynet-staging.desktop");
  expect(linuxDesktopName(null)).toBe("skynet.desktop");
});

it("knows the switch that an AppImage gets when the system blocks the sandbox", () => {
  const script = fs.readFileSync(path.join(__dirname, "../node_modules/app-builder-lib/out/targets/appimage/appImageUtil.js"), "utf8");
  const added = /^ {2}NO_SANDBOX=\(--(\S+)\)$/m.exec(script)?.[1];
  expect(runsWithoutSandbox({ hasSwitch: (name) => name === added })).toBe(true);
  expect(runsWithoutSandbox({ hasSwitch: () => false })).toBe(false);
  expect(NO_SANDBOX_TEXT).toContain(".deb");
});

const appWith = (switches: string[], isPackaged = true) => {
  const steps: string[] = [];
  let ready = () => {};
  const app = {
    isPackaged,
    commandLine: { hasSwitch: (name: string) => switches.includes(name) },
    whenReady: () => new Promise<void>((done) => (ready = done)),
    exit: (code: number) => steps.push(`exit ${code}`),
  };
  const stop = (platform: NodeJS.Platform) => stopWithoutSandbox(app, (_title, text) => steps.push(`show ${text}`), (line) => steps.push(`log ${line}`), platform);
  return { steps, stop, ready: () => ready() };
};

it("shows why it stops only when Electron is ready, then exits with no new start", async () => {
  const { steps, stop, ready } = appWith(["no-sandbox"]);
  expect(stop("linux")).toBe(true);
  await new Promise((done) => setImmediate(done));
  expect(steps).toEqual([`log ${NO_SANDBOX_TEXT}`]);
  ready();
  await vi.waitFor(() => expect(steps.slice(1)).toEqual([`show ${NO_SANDBOX_TEXT}`, "exit 0"]));
});

it("starts with the sandbox, from source, and on the other systems", () => {
  for (const [app, platform] of [[appWith([]), "linux"], [appWith(["no-sandbox"], false), "linux"], [appWith(["no-sandbox"]), "darwin"], [appWith(["no-sandbox"]), "win32"]] as const) {
    expect(app.stop(platform)).toBe(false);
    expect(app.steps).toEqual([]);
  }
});
