import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { killTree, pythonCommand } from "../src/main/platform/process-control";
import { buildChildEnv } from "../src/main/shell-env";
import { endAtQuit, killActiveCommands, ManagedProcess, runCommand } from "../src/main/supervisor";

vi.mock("../src/main/platform/process-control", async (original) => {
  const real = await original<typeof import("../src/main/platform/process-control")>();
  return { ...real, killTree: vi.fn(real.killTree) };
});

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

/** A Node script that starts a child with the same output, and writes both pids to the file "pids". */
const WITH_CHILD = `const child = require("node:child_process").spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { stdio: "inherit" });
require("node:fs").writeFileSync("pids", JSON.stringify([process.pid, child.pid]));
setInterval(() => {}, 1000);`;

const pidsIn = (dir: string): number[] => {
  try {
    return JSON.parse(fs.readFileSync(path.join(dir, "pids"), "utf8")) as number[];
  } catch {
    return [];
  }
};

describe("runCommand", () => {
  const ends = { "its time limit": 4_000, "killActiveCommands": undefined };
  it.each(Object.entries(ends))("ends the command and its child at %s", async (_name, timeoutMs) => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-supervisor-"));
    const done = runCommand(process.execPath, ["-e", WITH_CHILD], { env: buildChildEnv(process.env), cwd: dir, timeoutMs });
    await until(() => pidsIn(dir).length === 2, 20_000);
    const pids = pidsIn(dir);
    if (!timeoutMs) killActiveCommands(false);
    const out = await done;
    expect(out.code).not.toBe(0);
    if (timeoutMs) expect(out.stderr).toContain("[timeout after 4000 ms]");
    await until(() => !pids.some(alive));
  }, 40_000);

  it.skipIf(process.platform === "win32")("kills a number only once with the Windows rules, and does not wait for a child that stays", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-supervisor-"));
    const done = runCommand(process.execPath, ["-e", WITH_CHILD], { env: buildChildEnv(process.env), cwd: dir, timeoutMs: 3_000 });
    await until(() => pidsIn(dir).length === 2, 20_000);
    const [own, child] = pidsIn(dir) as [number, number];
    const platform = Object.getOwnPropertyDescriptor(process, "platform")!;
    vi.mocked(killTree).mockClear();
    // taskkill fails, so only the command itself ends and its child keeps the output open.
    vi.mocked(killTree).mockImplementation(() => {
      throw new Error("taskkill failed");
    });
    Object.defineProperty(process, "platform", { ...platform, value: "win32" });
    try {
      await until(() => !alive(own), 20_000);
      killActiveCommands(false);
      let ended = false;
      void done.then(() => (ended = true));
      await until(() => ended);
      expect(killTree).toHaveBeenCalledTimes(1);
      expect(alive(child)).toBe(true);
    } finally {
      Object.defineProperty(process, "platform", platform);
      vi.mocked(killTree).mockReset();
      process.kill(child, "SIGKILL");
    }
  }, 40_000);
});

it("ends a command of another module at a quit, not at a new start of the servers", async () => {
  const child = spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"]);
  endAtQuit(child);
  const ended = new Promise((resolve) => child.once("close", resolve));
  const early = vi.fn();
  child.once("close", early);
  killActiveCommands(false);
  await new Promise((resolve) => setTimeout(resolve, 300));
  expect(early).not.toHaveBeenCalled();
  killActiveCommands(true);
  await ended;
});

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

  it.skipIf(process.platform === "win32")("lets a service save its work on SIGTERM", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-supervisor-"));
    const script = `process.on("SIGTERM", () => { require("node:fs").writeFileSync("saved", "done"); process.exit(0); });
require("node:fs").writeFileSync("ready", "");
setInterval(() => {}, 1000);`;
    const proc = new ManagedProcess("svc", process.execPath, ["-e", script], { env: buildChildEnv(process.env), cwd: dir, logFile: path.join(dir, "svc.log") });
    proc.start();
    await until(() => fs.existsSync(path.join(dir, "ready")), 20_000);
    const started = Date.now();
    await proc.stop(15_000);
    expect(Date.now() - started).toBeLessThan(10_000);
    expect(fs.readFileSync(path.join(dir, "saved"), "utf8")).toBe("done");
    expect(proc.exitCode).toBe(0);
  }, 40_000);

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
    vi.mocked(killTree).mockClear();
    await proc.stop(10_000);
    expect(proc.exitCode).toBe(7);
    // After the exit the number can belong to another program.
    expect(killTree).not.toHaveBeenCalled();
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
  // Stops like the API: uvicorn saves, puts the old SIGTERM handler back, and raises the signal again.
  // A worker thread and a child outlive it.
  const SCRIPT = `import os, signal, subprocess, sys, threading, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open("pids.tmp", "w") as f:
    f.write(f"[{os.getpid()}, {child.pid}]")
os.rename("pids.tmp", "pids")
threading.Thread(target=time.sleep, args=(60,)).start()
stops = []
old = signal.signal(signal.SIGTERM, lambda *_: stops.append(1))
print("args", sys.argv, "stdin", repr(sys.stdin.read()), flush=True)
while not stops:
    time.sleep(0.05)
time.sleep(0.5)
with open("saved", "w") as f:
    f.write("done")
signal.signal(signal.SIGTERM, old)
signal.raise_signal(signal.SIGTERM)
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
      const started = Date.now();
      await proc.stop(15_000);
      expect(Date.now() - started).toBeLessThan(10_000);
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
