import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { pythonCommand } from "../src/main/platform/process-control";
import { buildChildEnv } from "../src/main/shell-env";
import { ManagedProcess } from "../src/main/supervisor";

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

async function until(check: () => boolean, timeoutMs = 5_000): Promise<void> {
  const end = Date.now() + timeoutMs;
  while (!check()) {
    if (Date.now() > end) throw new Error("timed out");
    await new Promise((r) => setTimeout(r, 20));
  }
}

describe("ManagedProcess", () => {
  afterEach(() => vi.restoreAllMocks());

  it.skipIf(process.platform === "win32")("kills the group's leftover children when the leader exits", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-supervisor-"));
    const pidFile = path.join(dir, "child.pid");
    const proc = new ManagedProcess("svc", "/bin/sh", ["-c", `sleep 30 & echo $! > ${pidFile}; exit 0`], {
      env: { PATH: "/usr/bin:/bin" },
      cwd: dir,
      logFile: path.join(dir, "svc.log"),
    });
    proc.start();
    await until(() => proc.exited);
    const childPid = Number(fs.readFileSync(pidFile, "utf8").trim());
    await until(() => !alive(childPid));
  });

  it.skipIf(process.platform === "win32")("sends no signal on stop after the service already exited", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-supervisor-"));
    const proc = new ManagedProcess("svc", "/bin/sh", ["-c", "exit 3"], {
      env: { PATH: "/usr/bin:/bin" },
      cwd: dir,
      logFile: path.join(dir, "svc.log"),
    });
    proc.start();
    await until(() => proc.exited);
    const kill = vi.spyOn(process, "kill");
    await proc.stop();
    expect(kill).not.toHaveBeenCalled();
    expect(proc.exitCode).toBe(3);
  });

  it("ends a child and its grandchild that ignore the stop request, after the grace period", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-supervisor-"));
    const pidFile = path.join(dir, "pids");
    const stubborn = 'process.on("SIGTERM", () => {}); setInterval(() => {}, 1000);';
    fs.writeFileSync(path.join(dir, "grandchild.cjs"), stubborn);
    fs.writeFileSync(
      path.join(dir, "child.cjs"),
      `${stubborn}
const child = require("node:child_process").spawn(process.execPath, ["grandchild.cjs"], { stdio: "ignore" });
require("node:fs").writeFileSync("pids", JSON.stringify([process.pid, child.pid]));`,
    );
    const proc = new ManagedProcess("svc", process.execPath, ["child.cjs"], { env: buildChildEnv(process.env), cwd: dir, logFile: path.join(dir, "svc.log") });
    proc.start();
    await until(() => fs.existsSync(pidFile) && fs.readFileSync(pidFile, "utf8").endsWith("]"), 20_000);
    const pids = JSON.parse(fs.readFileSync(pidFile, "utf8")) as number[];
    const started = Date.now();
    await proc.stop(500);
    expect(Date.now() - started).toBeGreaterThanOrEqual(450);
    await until(() => !pids.some(alive));
  }, 40_000);

  it.skipIf(process.platform === "win32")("closes stdin instead of a signal with the Windows rules", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-supervisor-"));
    const proc = new ManagedProcess("svc", process.execPath, ["-e", "process.stdin.resume().on('end', () => process.exit(7))"], {
      env: buildChildEnv(process.env),
      cwd: dir,
      logFile: path.join(dir, "svc.log"),
      platform: "win32",
    });
    proc.start();
    const kill = vi.spyOn(process, "kill");
    await proc.stop(10_000);
    expect(proc.exitCode).toBe(7);
    expect(kill).not.toHaveBeenCalled();
  }, 20_000);
});

/** Python on PATH. Windows must have it: without it the stop request is not proven there. */
function python(): string | null {
  if (process.platform === "win32") return "python";
  try {
    return execFileSync("/usr/bin/which", ["python3"], { encoding: "utf8" }).trim();
  } catch {
    return null;
  }
}

describe.skipIf(!python())("pythonCommand on Windows", () => {
  // Waits like the API: work in a loop, a Ctrl+C handler, and a child that outlives it.
  const SCRIPT = `import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open("pids.tmp", "w") as f:
    f.write(f"[{os.getpid()}, {child.pid}]")
os.rename("pids.tmp", "pids")
print("args", sys.argv, "stdin", repr(sys.stdin.read()), flush=True)
try:
    while True:
        time.sleep(0.05)
except KeyboardInterrupt:
    time.sleep(0.5)
    with open("saved", "w") as f:
        f.write("done")
`;

  it("lets the script save its work after stop, and leaves no grandchild on Windows", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet supervisor-"));
    fs.writeFileSync(path.join(dir, "main.py"), SCRIPT);
    const logFile = path.join(dir, "api.log");
    const args = pythonCommand("main.py", "win32").slice(1);
    const proc = new ManagedProcess("api", python()!, args, { env: buildChildEnv(process.env), cwd: dir, logFile, platform: "win32" });
    proc.start();
    const pidFile = path.join(dir, "pids");
    await until(() => proc.exited || (fs.existsSync(pidFile) && fs.readFileSync(logFile, "utf8").includes("stdin")), 30_000);
    expect(proc.exited, fs.readFileSync(logFile, "utf8")).toBe(false);
    const [own, grandchild] = JSON.parse(fs.readFileSync(pidFile, "utf8")) as [number, number];
    try {
      expect(alive(grandchild)).toBe(true);
      await proc.stop(15_000);
      expect(fs.readFileSync(path.join(dir, "saved"), "utf8")).toBe("done");
      expect(proc.exitCode).toBe(0);
      expect(fs.readFileSync(logFile, "utf8")).toContain("args ['main.py'] stdin ''");
      expect(alive(own)).toBe(false);
      if (process.platform === "win32") await until(() => !alive(grandchild));
    } finally {
      if (alive(grandchild)) process.kill(grandchild, "SIGKILL");
    }
  }, 60_000);
});
