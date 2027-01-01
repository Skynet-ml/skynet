import { execFileSync } from "node:child_process";
import { expect, it } from "vitest";
import { linuxDesktopName, installedProgram, relaunchCommand, userDataFolder, userUnitFolder, withoutAppImage } from "../src/main/platform/linux";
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
