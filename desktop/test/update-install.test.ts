import { execFileSync } from "node:child_process";
import crypto from "node:crypto";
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
const digest = (text: string) => crypto.createHash("sha512").update(text).digest("base64");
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
  const appImage = async (name: string, sha512 = digest("new")) => {
    const current = path.join(dir, name);
    const file = path.join(dir, "download");
    fs.writeFileSync(current, "old");
    fs.writeFileSync(file, "new");
    return { current, program: await installFile("linux-appimage", file, "1.3.0", sha512, { resourcesDir: dir, env: { APPIMAGE: current } }) };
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

  it("keeps the old AppImage when the new file changed after the download", async () => {
    await expect(appImage("Skynet.AppImage", digest("other"))).rejects.toThrow("not the file of the release");
    expect(fs.readFileSync(path.join(dir, "Skynet.AppImage"), "utf8")).toBe("old");
    expect(fs.readdirSync(dir).sort()).toEqual(["Skynet.AppImage", "download"]);
  });

  it("asks for the password once for a .deb, and lets apt add what is missing", async () => {
    const run = vi.fn<Run>(async () => {});
    const install = () => installFile("linux-deb", "/tmp/update.deb", "1.3.0", digest("new"), { resourcesDir: dir, env: {}, execPath: "/opt/Skynet/skynet", run });
    expect(await install()).toBe("/opt/Skynet/skynet");
    expect(run.mock.calls).toEqual([
      ["pkexec", ["--disable-internal-agent", "/bin/sh", "-c", expect.any(String), "sh", "/tmp/update.deb", crypto.createHash("sha512").update("new").digest("hex")]],
    ]);
    run.mockClear().mockRejectedValueOnce(failure(1));
    await install();
    expect(run.mock.calls[1]).toEqual(["pkexec", ["--disable-internal-agent", "apt-get", "install", "-f", "-y"]]);
    // apt-get can end well and keep the old version, or remove the package.
    run.mockClear().mockRejectedValueOnce(failure(1)).mockResolvedValueOnce().mockRejectedValueOnce(failure(1));
    await expect(install()).rejects.toThrow("the system did not install the new version");
    for (const code of [126, 127, "ENOENT"]) {
      run.mockClear().mockRejectedValueOnce(failure(code));
      await expect(install()).rejects.toThrow("failed");
      expect(run).toHaveBeenCalledOnce();
    }
  });

  it.each([
    ["installed 1.3.0", true],
    ["installed 1.2.0", false],
    ["unpacked 1.3.0", false],
    ["", false],
  ])("after apt, believes only dpkg: %j", async (answer, good) => {
    const bin = path.join(dir, "bin");
    fs.mkdirSync(bin);
    // The package and the version come from the file, so the name of the package can change.
    fs.writeFileSync(path.join(bin, "dpkg-deb"), '#!/bin/sh\n[ "$1 $2" = "-f /tmp/update.deb" ] || exit 2\ncase "$3" in Package) echo skynet ;; Version) echo 1.3.0 ;; esac\n', { mode: 0o755 });
    fs.writeFileSync(path.join(bin, "dpkg-query"), `#!/bin/sh\n[ "$3" = skynet ] && [ -n "${answer}" ] || exit 1\nprintf %s "${answer}"\n`, { mode: 0o755 });
    const run = vi.fn<Run>(async (program, args) => {
      if (program === "pkexec" && args[1] === "/bin/sh") throw failure(1);
      if (program !== "pkexec") execFileSync(program, args, { env: { PATH: `${bin}:${process.env.PATH}` }, stdio: "pipe" });
    });
    const install = installFile("linux-deb", "/tmp/update.deb", "1.3.0", digest("new"), { resourcesDir: dir, env: {}, execPath: "/opt/Skynet/skynet", run });
    if (good) expect(await install).toBe("/opt/Skynet/skynet");
    else await expect(install).rejects.toThrow("the system did not install the new version");
  });

  it("gives dpkg a checked copy of the .deb, and nothing when the file changed", async () => {
    const bin = path.join(dir, "bin");
    fs.mkdirSync(bin);
    // This dpkg shows the folder and the content of the file that it gets.
    fs.writeFileSync(path.join(bin, "dpkg"), `#!/bin/sh\nls -ld "$(dirname "$2")" > "${dir}/seen"\necho "$2" >> "${dir}/seen"\ncat "$2" >> "${dir}/seen"\n`, { mode: 0o755 });
    const file = path.join(dir, `it's "$(touch bad)".deb`);
    const run = vi.fn<Run>(async (_pkexec, [, program, ...args]) => {
      try {
        execFileSync(program, args, { cwd: dir, env: { PATH: `${bin}:${process.env.PATH}` }, stdio: "pipe" });
      } catch (err) {
        throw failure((err as { status: number }).status);
      }
    });
    const install = () => installFile("linux-deb", file, "1.3.0", digest("new"), { resourcesDir: dir, env: {}, execPath: "/opt/Skynet/skynet", run });
    for (const changed of ["changed", null]) {
      if (changed) fs.writeFileSync(file, changed);
      else fs.rmSync(file);
      await expect(install()).rejects.toThrow("the downloaded file changed");
    }
    expect(run).toHaveBeenCalledTimes(2);
    expect(fs.existsSync(path.join(dir, "seen"))).toBe(false);

    fs.writeFileSync(file, "new");
    await install();
    const [folder, copy, content] = fs.readFileSync(path.join(dir, "seen"), "utf8").split("\n");
    expect(folder).toMatch(/^drwx------/);
    expect(content).toBe("new");
    expect(copy).not.toBe(file);
    expect(fs.existsSync(path.dirname(copy))).toBe(false);
    expect(fs.existsSync(path.join(dir, "bad"))).toBe(false);
  });

  it("starts the Windows installer, with a question for more rights only when Windows needs it", async () => {
    const start = vi.fn<Start>(async () => {});
    const args = ["--updated", "/S", "--force-run"];
    const file = path.join(dir, "update.exe");
    fs.writeFileSync(file, "changed");
    const install = () => installFile("win32", file, "1.3.0", digest("new"), { resourcesDir: dir, start });
    await expect(install()).rejects.toThrow("not the file of the release");
    expect(start).not.toHaveBeenCalled();
    fs.writeFileSync(file, "new");
    expect(await install()).toBeNull();
    expect(start.mock.calls).toEqual([[file, args]]);
    start.mockRejectedValueOnce(failure("EACCES"));
    await expect(install()).rejects.toThrow("failed");
    const elevate = path.join(dir, "elevate.exe");
    fs.writeFileSync(elevate, "");
    start.mockRejectedValueOnce(failure("EACCES"));
    expect(await install()).toBeNull();
    expect(start).toHaveBeenLastCalledWith(elevate, [file, ...args]);
  });
});
