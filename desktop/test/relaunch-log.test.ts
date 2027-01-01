import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { transformSync } from "esbuild";
import { expect, it } from "vitest";

it.each([true, false])("keeps the reason of a failed systemd-run after the quit closed the log, and restarts also when the log is not writable: %s", async (writable) => {
  const source = fs.readFileSync(path.join(__dirname, "..", "src", "main", "index.ts"), "utf8");
  const body = ["log", "relaunch"].map((name) => new RegExp(`\\nfunction ${name}\\([\\s\\S]*?\\n}\\n`).exec(source)?.[0] ?? "").join("");
  const logsDir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-relaunch-"));
  try {
    const desktopLog = fs.createWriteStream(path.join(logsDir, "desktop.log"), { flags: "a" });
    desktopLog.on("error", () => undefined);
    const relaunches: unknown[] = [];
    const needs = {
      fs: { ...fs, readFileSync: () => "" },
      path,
      logsDir,
      desktopLog,
      process: { argv: [], pid: 1 },
      BACKGROUND_FLAG: "--background",
      launchesInQuit: [],
      relaunchArgs: () => ["skynet://open?text=private"],
      isLinux: () => true,
      runsInOwnUnit: () => true,
      appUserModelId: () => "com.example.app",
      afterExitArgs: () => [],
      installedProgram: () => "/opt/app",
      execFileSync: () => {
        throw Object.assign(new Error("Command failed: systemd-run skynet://open?text=private"), { status: 1 });
      },
      app: { relaunch: (options: unknown) => relaunches.push(options) },
      relaunchCommand: (args: string[]) => ({ args }),
    };
    const relaunch = new Function(...Object.keys(needs), `${transformSync(body, { loader: "ts" }).code}; return relaunch;`)(...Object.values(needs)) as () => void;
    await new Promise<void>((done) => desktopLog.end(done));
    if (!writable) fs.rmSync(logsDir, { recursive: true });
    relaunch();
    if (writable) {
      const text = fs.readFileSync(path.join(logsDir, "desktop.log"), "utf8");
      expect(text).toMatch(/^\d{4}-\S+Z relaunch outside the unit: exit 1\n$/);
    }
    expect(relaunches).toHaveLength(1);
  } finally {
    fs.rmSync(logsDir, { recursive: true, force: true });
  }
});
