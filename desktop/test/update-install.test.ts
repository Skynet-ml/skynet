import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { installerPackage, installFile, type Run, type Start } from "../src/main/update-install";

let dir = "";
beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-installer-"));
});
afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));
const failure = (code: number | string) => Object.assign(new Error("failed"), { code });

describe("installerPackage", () => {
  it("knows an AppImage by its path, and a .deb by the package that owns the program", async () => {
    const owned = vi.fn<Run>(async () => {});
    expect(await installerPackage("win32", {}, "C:\\Skynet.exe", owned)).toBe("win32");
    expect(await installerPackage("linux", { APPIMAGE: "/home/me/Skynet.AppImage" }, "/tmp/.mount/skynet", owned)).toBe("linux-appimage");
    expect(owned).not.toHaveBeenCalled();
    expect(await installerPackage("linux", {}, "/opt/Sky[net]/skynet", owned)).toBe("linux-deb");
    expect(owned).toHaveBeenCalledWith("dpkg", ["--search", "/opt/Sky\\[net]/skynet"], 2000);
  });

  it("is null for an unpacked copy and for another package manager", async () => {
    const unknown: Run = async () => {
      throw failure(1);
    };
    expect(await installerPackage("linux", { APPIMAGE: "Skynet.AppImage" }, "/home/me/squashfs-root/skynet", unknown)).toBeNull();
  });
});

describe("installFile", () => {
  const appImage = async (name: string) => {
    const current = path.join(dir, name);
    const file = path.join(dir, "download");
    fs.writeFileSync(current, "old");
    fs.writeFileSync(file, "new");
    return { current, program: await installFile("linux-appimage", file, "1.3.0", { resourcesDir: dir, env: { APPIMAGE: current } }) };
  };

  it("keeps the name of an AppImage that the user named, and makes it a program", async () => {
    const { current, program } = await appImage("Skynet.AppImage");
    expect(program).toBe(current);
    expect(fs.readFileSync(current, "utf8")).toBe("new");
    expect(fs.statSync(current).mode & 0o777).toBe(0o755);
    expect(fs.readdirSync(dir).sort()).toEqual(["Skynet.AppImage", "download"]);
  });

  it("gives an AppImage with a version in its name the new name", async () => {
    const { current, program } = await appImage("Skynet-1.2.0-linux-x86_64.AppImage");
    expect(program).toBe(path.join(dir, "Skynet-1.3.0-linux-x86_64.AppImage"));
    expect(fs.existsSync(current)).toBe(false);
  });

  it("asks for the password once for a .deb, and lets apt add what is missing", async () => {
    const run = vi.fn<Run>(async () => {});
    const install = () => installFile("linux-deb", "/tmp/update.deb", "1.3.0", { resourcesDir: dir, env: {}, execPath: "/opt/Skynet/skynet", run });
    expect(await install()).toBe("/opt/Skynet/skynet");
    expect(run.mock.calls).toEqual([["pkexec", ["--disable-internal-agent", "dpkg", "-i", "/tmp/update.deb"]]]);
    run.mockClear().mockRejectedValueOnce(failure(1));
    await install();
    expect(run.mock.calls[1]).toEqual(["pkexec", ["--disable-internal-agent", "apt-get", "install", "-f", "-y"]]);
    for (const code of [126, 127, "ENOENT"]) {
      run.mockClear().mockRejectedValueOnce(failure(code));
      await expect(install()).rejects.toThrow("failed");
      expect(run).toHaveBeenCalledOnce();
    }
  });

  it("starts the Windows installer, with a question for more rights only when Windows needs it", async () => {
    const start = vi.fn<Start>(async () => {});
    const args = ["--updated", "/S", "--force-run"];
    const install = () => installFile("win32", "update.exe", "1.3.0", { resourcesDir: dir, start });
    expect(await install()).toBeNull();
    expect(start.mock.calls).toEqual([["update.exe", args]]);
    start.mockRejectedValueOnce(failure("EACCES"));
    await expect(install()).rejects.toThrow("failed");
    const elevate = path.join(dir, "elevate.exe");
    fs.writeFileSync(elevate, "");
    start.mockRejectedValueOnce(failure("EACCES"));
    expect(await install()).toBeNull();
    expect(start).toHaveBeenLastCalledWith(elevate, ["update.exe", ...args]);
  });
});
