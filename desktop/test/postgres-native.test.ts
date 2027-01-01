import { execFileSync } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  linuxProcessInfo,
  NativePostgres,
  nativeDatabaseUrl,
  parseProcessInfo,
  PG_BIN_ENV,
  postgresBinDir,
  runPostgresProgram,
  scramVerifier,
  startNativePostgres,
  stopNativePostgres,
  windowsProcessInfo,
  type NativePostgresDeps,
  type ProcessInfo,
  type RunOptions,
} from "../src/main/postgres-native";

// A fake value with the length and the letters that secrets.ts makes.
const PASSWORD = "ab".repeat(24);
const NOW_S = 1_800_000_000;

interface Call {
  program: string;
  args: string[];
  opts: RunOptions;
}

let state: string;
let dataDir: string;
let calls: Call[];
let logs: string[];
/** Live processes of the fake system, by pid. */
let live: Map<number, ProcessInfo>;
let busyPorts: Set<number>;
let initMajor: string;
let passwordFileText: string;
/** Replaces the fake answer of one program call. */
let intercept: (call: Call) => { code: number; stdout: string; stderr: string } | null | Promise<null>;
let nextPid: number;

const pidFile = () => path.join(dataDir, "postmaster.pid");
const writePid = (pid: number, folder: string, startS = NOW_S) => fs.writeFileSync(pidFile(), `${pid}\n${folder}\n${startS}\n48140\n\n127.0.0.1\n`);
const ran = (program: string, verb?: string) => calls.filter((c) => c.program === program && (!verb || c.args[0] === verb));

/** A fake of the three Postgres programs. It keeps the same files as the real ones. */
const deps = (): NativePostgresDeps => ({
  binDir: "/programs",
  env: { PATH: "/usr/bin", PGPORT: "5432", PGOPTIONS: "-c x=y" },
  logFile: path.join(state, "postgres.log"),
  log: (line) => logs.push(line),
  probe: async (port) => !busyPorts.has(port),
  processInfo: async (pid) => live.get(pid) ?? null,
  run: async (file, args, opts) => {
    const call = { program: path.basename(file).replace(/\.exe$/, ""), args, opts };
    calls.push(call);
    const answer = await intercept(call);
    if (answer) return answer;
    if (call.program === "initdb") {
      const dir = args[args.indexOf("-D") + 1];
      passwordFileText = fs.readFileSync(args.find((a) => a.startsWith("--pwfile="))?.slice(9) as string, "utf8");
      fs.mkdirSync(dir);
      fs.writeFileSync(path.join(dir, "PG_VERSION"), `${initMajor}\n`);
    } else if (args[0] === "start") {
      const pid = nextPid++;
      live.set(pid, { name: "postgres.exe", startedAtMs: NOW_S * 1000 - 300 });
      writePid(pid, dataDir);
    } else if (args[0] === "stop") {
      live.delete(Number(fs.readFileSync(pidFile(), "utf8").split("\n")[0]));
      fs.rmSync(pidFile());
    }
    return { code: 0, stdout: "", stderr: "" };
  },
});

beforeEach(() => {
  state = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-pg-native-"));
  dataDir = path.join(state, "postgres");
  calls = [];
  logs = [];
  live = new Map();
  busyPorts = new Set();
  initMajor = "16";
  passwordFileText = "";
  intercept = () => null;
  nextPid = 4000;
});

afterEach(() => {
  vi.restoreAllMocks();
  fs.rmSync(state, { recursive: true, force: true, maxRetries: 5 });
});

/** A cluster that ran before, with no server now. */
async function usedCluster() {
  await startNativePostgres(deps(), state, PASSWORD);
  await stopNativePostgres(deps(), state);
  calls = [];
  logs = [];
}

describe("first start", () => {
  it("makes a UTF-8 cluster with SCRAM and a fixed locale, then starts it", async () => {
    const url = await startNativePostgres(deps(), state, PASSWORD);
    expect(url).toBe(`postgresql://skynet:${PASSWORD}@127.0.0.1:48140/postgres`);
    // Only these programs run: the app opens with no Docker.
    expect(calls.map((c) => c.program)).toEqual(["initdb", "pg_ctl"]);
    expect(calls[0].args).toEqual(expect.arrayContaining(["--auth=scram-sha-256", "--encoding=UTF8", "--locale=C", "--locale-provider=icu", "--icu-locale=und"]));
    expect(passwordFileText).toBe(`${PASSWORD}\n`);
    expect(fs.readdirSync(state).sort()).toEqual(["postgres", "postgres-password.sha256"]);
  });

  it("listens only on 127.0.0.1", async () => {
    await startNativePostgres(deps(), state, PASSWORD);
    const args = ran("pg_ctl", "start")[0].args;
    expect(args[args.indexOf("-o") + 1]).toBe(
      "-p 48140 -c listen_addresses=127.0.0.1 -c unix_socket_directories= -c log_min_messages=log -c log_error_verbosity=terse -c log_min_error_statement=panic",
    );
  });

  it("starts the server with no output pipe and without the user's own Postgres settings", async () => {
    await startNativePostgres(deps(), state, PASSWORD);
    expect(ran("pg_ctl", "start")[0].opts.ignoreOutput).toBe(true);
    expect(ran("initdb")[0].opts.env).toEqual({ PATH: "/usr/bin", LC_ALL: "C" });
    for (const call of ran("pg_ctl")) expect(call.opts.env).toEqual({ PATH: "/usr/bin" });
  });

  it("uses the C locale when these Postgres programs have no ICU", async () => {
    intercept = (c) => {
      if (!c.args.includes("--locale-provider=icu")) return null;
      fs.mkdirSync(path.join(state, "postgres.new"));
      return { code: 1, stdout: "", stderr: "initdb: error: ICU is not supported in this build\n" };
    };
    await startNativePostgres(deps(), state, PASSWORD);
    expect(ran("initdb")).toHaveLength(2);
    expect(ran("initdb")[1].args).toContain("--locale=C");
    expect(ran("initdb")[1].args.join(" ")).not.toContain("icu");
    expect(passwordFileText).toBe(`${PASSWORD}\n`);
    expect(fs.readdirSync(state).sort()).toEqual(["postgres", "postgres-password.sha256"]);
  });

  it("keeps the password out of the arguments, the environment and the log", async () => {
    await startNativePostgres(deps(), state, PASSWORD);
    fs.rmSync(path.join(state, "postgres-password.sha256"));
    await startNativePostgres(deps(), state, PASSWORD);
    await stopNativePostgres(deps(), state);
    expect(ran("postgres")).toHaveLength(1);
    expect(JSON.stringify([calls, logs])).not.toContain(PASSWORD);
  });

  it("starts again from zero when an earlier first start stopped half way", async () => {
    fs.mkdirSync(path.join(state, "postgres.new"));
    fs.writeFileSync(path.join(state, "postgres.new", "PG_VERSION"), "16\n");
    fs.writeFileSync(path.join(state, "postgres-init.pw"), "old");
    await startNativePostgres(deps(), state, PASSWORD);
    expect(ran("initdb")).toHaveLength(1);
    expect(fs.existsSync(path.join(state, "postgres-init.pw"))).toBe(false);
  });

  it("deletes the password file and leaves no cluster when initdb fails", async () => {
    intercept = (c) => (c.program === "initdb" ? { code: 1, stdout: "", stderr: "initdb: error: no space\n" } : null);
    await expect(startNativePostgres(deps(), state, PASSWORD)).rejects.toThrow(/could not create its database: initdb: error: no space/);
    // Only a build without ICU gets a second try.
    expect(ran("initdb")).toHaveLength(1);
    expect(fs.readdirSync(state)).toEqual([]);
  });

  it("refuses programs of another major version", async () => {
    initMajor = "17";
    await expect(startNativePostgres(deps(), state, PASSWORD)).rejects.toThrow(/from Postgres 17/);
    expect(fs.existsSync(dataDir)).toBe(false);
  });
});

describe("the move of the new cluster on Windows", () => {
  const rename = fs.renameSync;

  it("tries again while a virus scanner holds the files", async () => {
    const spy = vi.spyOn(fs, "renameSync").mockImplementationOnce(() => {
      throw Object.assign(new Error("busy"), { code: "EPERM" });
    });
    await startNativePostgres(deps(), state, PASSWORD);
    expect(spy).toHaveBeenCalledTimes(2);
    expect(fs.existsSync(path.join(dataDir, "PG_VERSION"))).toBe(true);
  });

  it("removes an empty data folder first", async () => {
    fs.mkdirSync(dataDir);
    vi.spyOn(fs, "renameSync").mockImplementation((from, to) => {
      // Windows, unlike a Mac, refuses to replace an empty folder.
      if (fs.existsSync(to)) throw Object.assign(new Error("exists"), { code: "EEXIST" });
      rename(from, to);
    });
    await startNativePostgres(deps(), state, PASSWORD);
    expect(fs.existsSync(path.join(dataDir, "PG_VERSION"))).toBe(true);
  });
});

describe("later start", () => {
  it("uses the same data and does not run initdb again", async () => {
    await usedCluster();
    fs.writeFileSync(path.join(dataDir, "user-data"), "keep");
    await startNativePostgres(deps(), state, PASSWORD);
    expect(calls.map((c) => c.program)).toEqual(["pg_ctl"]);
    expect(fs.readFileSync(path.join(dataDir, "user-data"), "utf8")).toBe("keep");
  });

  it("sets the new password when the secrets were made again", async () => {
    await usedCluster();
    const other = "f".repeat(48);
    expect(await startNativePostgres(deps(), state, other)).toContain(other);
    const single = ran("postgres")[0];
    expect(single.args).toEqual(["--single", "-D", dataDir, "postgres"]);
    expect(single.opts.input).toMatch(/^ALTER ROLE skynet PASSWORD 'SCRAM-SHA-256\$4096:[^']+'\n$/);
    calls = [];
    await stopNativePostgres(deps(), state);
    await startNativePostgres(deps(), state, other);
    expect(ran("postgres")).toHaveLength(0);
  });

  it("does not start when the new password is refused, and tries again next time", async () => {
    await usedCluster();
    intercept = (c) => (c.program === "postgres" ? { code: 0, stdout: "", stderr: 'ERROR:  role "skynet" does not exist\n' } : null);
    for (let i = 0; i < 2; i++) await expect(startNativePostgres(deps(), state, "f".repeat(48))).rejects.toThrow(/could not set the new password/);
    expect(ran("postgres")).toHaveLength(2);
    expect(ran("pg_ctl", "start")).toHaveLength(0);
  });

  it("refuses data of another major version and does not change it", async () => {
    fs.mkdirSync(dataDir);
    fs.writeFileSync(path.join(dataDir, "PG_VERSION"), "15\n");
    await expect(startNativePostgres(deps(), state, PASSWORD)).rejects.toThrow(/from Postgres 15, and this version of Skynet uses Postgres 16/);
    expect(calls).toEqual([]);
    expect(fs.readdirSync(dataDir)).toEqual(["PG_VERSION"]);
  });

  it("refuses a data folder that is not a cluster and does not change it", async () => {
    fs.mkdirSync(dataDir);
    fs.writeFileSync(path.join(dataDir, "notes.txt"), "mine");
    await expect(startNativePostgres(deps(), state, PASSWORD)).rejects.toThrow(/not a complete Postgres database/);
    expect(calls).toEqual([]);
    expect(fs.readdirSync(dataDir)).toEqual(["notes.txt"]);
  });
});

describe("ports", () => {
  it("skips a used port", async () => {
    busyPorts.add(48140);
    expect(await startNativePostgres(deps(), state, PASSWORD)).toContain("127.0.0.1:48141/");
  });

  it("takes the next port when another program takes the first one during the start", async () => {
    intercept = (c) => {
      if (c.args[0] !== "start" || busyPorts.size) return null;
      busyPorts.add(48140);
      return { code: 1, stdout: "", stderr: "" };
    };
    expect(await startNativePostgres(deps(), state, PASSWORD)).toContain("127.0.0.1:48141/");
  });

  it("names the server log when the start fails for another reason", async () => {
    intercept = (c) => (c.args[0] === "start" ? { code: 1, stdout: "", stderr: "" } : null);
    await expect(startNativePostgres(deps(), state, PASSWORD)).rejects.toThrow(/Postgres did not start\. Its log is .*postgres\.log/);
    expect(ran("pg_ctl", "start")).toHaveLength(1);
  });
});

describe("a server from an earlier session", () => {
  const postgres = (startedAtMs = NOW_S * 1000 - 300) => ({ name: "postgres.exe", startedAtMs });

  it("stops the old server of this data folder after a crash, then starts", async () => {
    await usedCluster();
    live.set(77, postgres());
    writePid(77, dataDir);
    await startNativePostgres(deps(), state, PASSWORD);
    expect(calls.map((c) => c.args[0])).toEqual(["stop", "start"]);
    expect(live.has(77)).toBe(false);
  });

  it("leaves the file of a dead server to Postgres", async () => {
    await usedCluster();
    writePid(77, dataDir);
    await stopNativePostgres(deps(), state);
    expect(calls).toEqual([]);
    expect(fs.existsSync(pidFile())).toBe(true);
  });

  it.each([
    ["another program", { name: "chrome.exe", startedAtMs: NOW_S * 1000 - 300 }],
    ["another Postgres that started later", { name: "postgres.exe", startedAtMs: NOW_S * 1000 + 3_600_000 }],
    ["a Postgres that started long before", { name: "postgres.exe", startedAtMs: NOW_S * 1000 - 3_600_000 }],
  ])("never signals %s that has the pid now", async (_what, info) => {
    await usedCluster();
    live.set(77, info);
    writePid(77, dataDir);
    await stopNativePostgres(deps(), state);
    expect(calls).toEqual([]);
    expect(live.has(77)).toBe(true);
    // The old file would stop the next start.
    expect(fs.existsSync(pidFile())).toBe(false);
  });

  // A step of the Linux clock moves the start time that /proc gives, and not the one in the file.
  it("stops its Linux server after the clock moved", async () => {
    await usedCluster();
    live.set(77, { name: "postgres", startedAtMs: NOW_S * 1000 + 3_600_000, folder: dataDir });
    writePid(77, dataDir);
    await stopNativePostgres(deps(), state);
    expect(calls.map((c) => c.args[0])).toEqual(["stop"]);
  });

  it.each([
    ["of another folder", "/var/lib/postgresql/16/main"],
    ["of another user", null],
  ])("never signals a Linux Postgres %s that started at the same time", async (_what, folder) => {
    await usedCluster();
    live.set(77, { name: "postgres", startedAtMs: NOW_S * 1000 - 300, folder });
    writePid(77, dataDir);
    await stopNativePostgres(deps(), state);
    expect(calls).toEqual([]);
    expect(live.has(77)).toBe(true);
    expect(fs.existsSync(pidFile())).toBe(false);
  });

  it("keeps the file of a copied folder while the Linux server of the first folder runs", async () => {
    await usedCluster();
    const first = path.join(state, "other-data");
    live.set(77, { name: "postgres", startedAtMs: NOW_S * 1000 + 3_600_000, folder: first });
    writePid(77, first);
    await expect(stopNativePostgres(deps(), state)).rejects.toThrow(/of another folder/);
    expect(calls).toEqual([]);
    expect(fs.existsSync(pidFile())).toBe(true);
  });

  it("neither signals a live server of another folder nor deletes its file", async () => {
    await usedCluster();
    live.set(77, postgres());
    writePid(77, path.join(state, "other-data"));
    await expect(stopNativePostgres(deps(), state)).rejects.toThrow(/of another folder/);
    expect(calls).toEqual([]);
    expect(fs.existsSync(pidFile())).toBe(true);
  });

  // Postgres writes its folder in the code page of the Windows system.
  it.each([
    ["José Núñez", Buffer.from("José Núñez", "latin1")],
    ["שלום", Buffer.from([0xf9, 0xec, 0xe5, 0xed])],
    ["表 (1)", Buffer.concat([Buffer.from([0x95, 0x5c]), Buffer.from(" (1)")])],
  ])("stops its server in the user folder %s", async (user, bytes) => {
    const home = path.join(state, user);
    dataDir = path.join(home, "postgres");
    await startNativePostgres(deps(), home, PASSWORD);
    const [pid, , ...rest] = fs.readFileSync(pidFile(), "utf8").split("\n");
    fs.writeFileSync(pidFile(), Buffer.concat([Buffer.from(`${pid}\n${state}/`), bytes, Buffer.from(`/postgres\n${rest.join("\n")}`)]));
    calls = [];
    await stopNativePostgres(deps(), home);
    expect(calls.map((c) => c.args[0])).toEqual(["stop"]);
    expect(live.size).toBe(0);
  });

  it("does nothing when the system cannot name the process", async () => {
    await usedCluster();
    writePid(77, dataDir);
    const unknown = { ...deps(), processInfo: async () => Promise.reject(new Error("no answer")) };
    await expect(startNativePostgres(unknown, state, PASSWORD)).rejects.toThrow("no answer");
    expect(calls).toEqual([]);
    expect(fs.existsSync(pidFile())).toBe(true);
  });

  it("removes an empty file from a power loss, and refuses a file it cannot read", async () => {
    await usedCluster();
    fs.writeFileSync(pidFile(), "\0\0\0");
    await stopNativePostgres(deps(), state);
    expect(fs.existsSync(pidFile())).toBe(false);
    fs.writeFileSync(pidFile(), "77\n");
    await expect(stopNativePostgres(deps(), state)).rejects.toThrow(/cannot read .*postmaster\.pid/);
    expect(calls).toEqual([]);
  });
});

describe("a recovery that is longer than the wait of pg_ctl", () => {
  /** `pg_ctl start` gives up, but its server still runs. */
  const slowStart = (c: Call) => {
    if (c.args[0] !== "start") return null;
    live.set(77, { name: "postgres.exe", startedAtMs: NOW_S * 1000 - 300 });
    setStatus("starting");
    return { code: 1, stdout: "", stderr: "" };
  };
  const setStatus = (status: string) => fs.writeFileSync(pidFile(), `77\n${dataDir}\n${NOW_S}\n48140\n\n127.0.0.1\n  1 2\n${status}\n`);

  it("waits until the server is ready", async () => {
    intercept = slowStart;
    const start = startNativePostgres(deps(), state, PASSWORD);
    setTimeout(() => setStatus("ready   "), 300);
    expect(await start).toContain("127.0.0.1:48140/");
    expect(ran("pg_ctl").map((c) => c.args[0])).toEqual(["start"]);
    expect(live.has(77)).toBe(true);
  });

  it("stops the server when the app quits", async () => {
    intercept = slowStart;
    const pg = new NativePostgres(deps(), state);
    const start = pg.start(PASSWORD).catch((err: Error) => err.message);
    await vi.waitFor(() => expect(live.has(77)).toBe(true));
    await pg.stop();
    expect(await start).toBe("Skynet quits.");
    expect(ran("pg_ctl").map((c) => c.args[0])).toEqual(["start", "stop"]);
    expect(live.size).toBe(0);
  });
});

describe("a password change that a crash interrupted", () => {
  // The single-user mode writes a negative pid, and `pg_ctl stop` cannot stop it.
  it("starts again when that program is gone", async () => {
    await usedCluster();
    writePid(-77, dataDir);
    await startNativePostgres(deps(), state, PASSWORD);
    expect(calls.map((c) => c.args[0])).toEqual(["start"]);
  });

  it("asks the user to wait while that program still runs", async () => {
    await usedCluster();
    writePid(-77, dataDir);
    live.set(77, { name: "postgres.exe", startedAtMs: NOW_S * 1000 - 300 });
    await expect(startNativePostgres(deps(), state, PASSWORD)).rejects.toThrow(/still busy/);
    expect(calls).toEqual([]);
    expect(fs.existsSync(pidFile())).toBe(true);
  });
});

describe("a quit during the start", () => {
  const settled = (start: Promise<string>) => start.then(() => "started", (err: Error) => err.message);

  it("ends initdb and starts no server", async () => {
    const pg = new NativePostgres(deps(), state);
    let reached = () => {};
    const inInit = new Promise<void>((r) => (reached = r));
    intercept = (c) =>
      c.program !== "initdb"
        ? null
        : new Promise((r) => {
            c.opts.signal?.addEventListener("abort", () => r(null));
            reached();
          });
    const start = settled(pg.start(PASSWORD));
    await inInit;
    await pg.stop();
    expect(await start).toBe("Skynet quits.");
    expect(calls.map((c) => c.program)).toEqual(["initdb"]);
  });

  it("deletes the password file when initdb does not end in time", { timeout: 15_000 }, async () => {
    const pg = new NativePostgres(deps(), state);
    intercept = (c) => (c.program === "initdb" ? new Promise(() => undefined) : null);
    void pg.start(PASSWORD);
    const file = path.join(state, "postgres-init.pw");
    await vi.waitFor(() => expect(fs.existsSync(file)).toBe(true));
    await pg.stop();
    expect(fs.existsSync(file)).toBe(false);
  });

  it("waits for pg_ctl start, which it never ends, and then stops the server", async () => {
    const pg = new NativePostgres(deps(), state);
    let reached = () => {};
    let go = () => {};
    const inStart = new Promise<void>((r) => (reached = r));
    intercept = (c) =>
      c.args[0] !== "start"
        ? null
        : new Promise((r) => {
            go = () => r(null);
            reached();
          });
    const start = settled(pg.start(PASSWORD));
    await inStart;
    const stop = pg.stop();
    go();
    await Promise.all([start, stop]);
    expect(ran("pg_ctl", "start")[0].opts.signal).toBeUndefined();
    expect(ran("pg_ctl").map((c) => c.args[0])).toEqual(["start", "stop"]);
    expect(live.size).toBe(0);
  });

  it("does not try another port after the quit", async () => {
    const pg = new NativePostgres(deps(), state);
    let stop = Promise.resolve();
    intercept = (c) => {
      if (c.args[0] !== "start") return null;
      stop = pg.stop();
      busyPorts.add(48140);
      return { code: 1, stdout: "", stderr: "" };
    };
    expect(await settled(pg.start(PASSWORD))).toBe("Skynet quits.");
    await stop;
    expect(ran("pg_ctl", "start")).toHaveLength(1);
  });
});

describe("the real program runner", () => {
  const env = Object.fromEntries(Object.entries(process.env).filter((e): e is [string, string] => e[1] !== undefined));
  const node = (script: string, opts: Partial<RunOptions> = {}) =>
    runPostgresProgram(process.execPath, ["-e", script], { env, timeoutMs: 20_000, ...opts });

  it("gives the exit code and the output, and passes the input", async () => {
    const script = "process.stdin.on('data', d => process.stdout.write(d)).on('end', () => { console.error('bad'); process.exitCode = 3 })";
    expect(await node(script, { input: "שלום" })).toEqual({ code: 3, stdout: "שלום", stderr: "bad\n" });
  });

  it("does not throw for a program that is missing, late or ended early", async () => {
    expect((await runPostgresProgram(path.join(state, "missing"), [], { env, timeoutMs: 1000, input: "x" })).code).not.toBe(0);
    expect((await node("setInterval(() => {}, 1000)", { timeoutMs: 200 })).code).not.toBe(0);
    const quit = new AbortController();
    const long = node("setInterval(() => {}, 1000)", { signal: quit.signal });
    quit.abort();
    expect((await long).code).not.toBe(0);
  });

  it("ends a program together with its child that holds the output", async () => {
    // `initdb` on Windows starts itself again and waits.
    const script = "require('child_process').spawn(process.execPath, ['-e', 'setTimeout(() => {}, 8000)'], { stdio: 'inherit' }).on('spawn', () => console.log('up'))";
    const quit = new AbortController();
    const start = Date.now();
    setTimeout(() => quit.abort(), 1000);
    for (const opts of [{ signal: quit.signal }, { timeoutMs: 1000 }]) {
      const res = await node(script, opts);
      expect(res.stdout).toBe("up\n");
      expect(res.code).not.toBe(0);
    }
    expect(Date.now() - start).toBeLessThan(6000);
  });

  it("ends when pg_ctl ends, and the server lives on", async () => {
    const out = path.join(state, "server.pid");
    // The parent plays pg_ctl: it starts a server that inherits its output, writes the pid and ends.
    const script = `const c = require('child_process').spawn(process.execPath, ['-e', 'setTimeout(() => {}, 15000)'], { stdio: 'inherit', detached: true });
      require('fs').writeFileSync(${JSON.stringify(out)}, String(c.pid)); c.unref()`;
    expect((await node(script, { ignoreOutput: true })).code).toBe(0);
    const pid = Number(fs.readFileSync(out, "utf8"));
    // Signal 0 only asks if the process lives.
    expect(process.kill(pid, 0)).toBe(true);
    process.kill(pid);
  });

  it("lets the server live on when pg_ctl does not end in time", async () => {
    const out = path.join(state, "server.pid");
    // On a Mac the server is in the process group of its parent, so a kill of the tree would end it.
    // On Windows, Node puts a child that is not detached into a job that ends with Node. The server of the
    // real pg_ctl is in no such job. A kill of the tree finds a detached child too.
    const script = `const c = require('child_process').spawn(process.execPath, ['-e', 'setTimeout(() => {}, 15000)'], { stdio: 'ignore', detached: process.platform === 'win32' });
      require('fs').writeFileSync(${JSON.stringify(out)}, String(c.pid))`;
    expect((await node(script, { ignoreOutput: true, timeoutMs: 2000 })).code).not.toBe(0);
    const pid = Number(fs.readFileSync(out, "utf8"));
    // A killed process can stay visible for a moment.
    await new Promise((r) => setTimeout(r, 300));
    expect(process.kill(pid, 0)).toBe(true);
    process.kill(pid);
  });
});

describe("process information", () => {
  it("reads the name and the start time of a Linux process", async () => {
    const proc = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-proc-"));
    try {
      fs.writeFileSync(path.join(proc, "stat"), `cpu 1 2\nbtime ${NOW_S}\n`);
      fs.mkdirSync(path.join(proc, "42"));
      // Field 22 is the start, in ticks of 10 ms after the boot.
      fs.writeFileSync(path.join(proc, "42", "stat"), `42 (a) b) S ${Array.from({ length: 18 }, () => "0").join(" ")} 1234 0\n`);
      expect(await linuxProcessInfo(42, proc)).toEqual({ name: "a) b", startedAtMs: NOW_S * 1000 + 12_340 });
      expect(await linuxProcessInfo(43, proc)).toBeNull();
      fs.writeFileSync(path.join(proc, "42", "stat"), "42");
      await expect(linuxProcessInfo(42, proc)).rejects.toThrow(/unclear/);
    } finally {
      fs.rmSync(proc, { recursive: true, force: true });
    }
  });

  it("reads the folder of a Linux Postgres, and never guesses it", async () => {
    const proc = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-proc-"));
    const own = process.getuid?.() ?? 1000;
    const status = (uid: number) => fs.writeFileSync(path.join(proc, "42", "status"), `Name:\tpostgres\nUid:\t${uid}\t${uid}\t${uid}\t${uid}\n`);
    try {
      fs.writeFileSync(path.join(proc, "stat"), `btime ${NOW_S}\n`);
      fs.mkdirSync(path.join(proc, "42"));
      fs.writeFileSync(path.join(proc, "42", "stat"), `42 (postgres) S ${Array.from({ length: 18 }, () => "0").join(" ")} 1234 0\n`);
      status(own);
      fs.symlinkSync("/data/postgres", path.join(proc, "42", "cwd"));
      expect(await linuxProcessInfo(42, proc, own)).toMatchObject({ name: "postgres", folder: "/data/postgres" });
      const denied = Object.assign(new Error("EACCES"), { code: "EACCES" });
      vi.spyOn(fs, "readlinkSync").mockImplementation(() => {
        throw denied;
      });
      await expect(linuxProcessInfo(42, proc, own)).rejects.toThrow("EACCES");
      status(own + 1);
      expect(await linuxProcessInfo(42, proc, own)).toMatchObject({ folder: null });
      // The process ended after the first read.
      denied.code = "ENOENT";
      status(own);
      expect(await linuxProcessInfo(42, proc, own)).toBeNull();
    } finally {
      fs.rmSync(proc, { recursive: true, force: true });
    }
  });

  it("reads the start time and the name, and refuses an unclear answer", () => {
    // .NET: DateTime(2027, 1, 15, 8, 0, 0).Ticks
    expect(parseProcessInfo("639355968000000000 postgres\r\n")).toEqual({ name: "postgres", startedAtMs: NOW_S * 1000 });
    expect(parseProcessInfo("none\r\n")).toBeNull();
    for (const text of ["", "postgres", "error 5"]) expect(() => parseProcessInfo(text)).toThrow(/unclear/);
  });

  it.runIf(process.platform === "win32")("asks the real Windows", { timeout: 60_000 }, async () => {
    expect((await windowsProcessInfo(process.pid))?.name).toMatch(/^node/i);
    // Windows pids are multiples of four, so no process has this one.
    expect(await windowsProcessInfo(2_000_000_001)).toBeNull();
    // A process of another account: Get-Process cannot read its start time.
    const pid = Number(execFileSync("powershell.exe", ["-NoProfile", "-Command", "(Get-Process services).Id"], { encoding: "utf8" }));
    const service = await windowsProcessInfo(pid);
    expect(service?.name).toBe("services.exe");
    expect(service?.startedAtMs).toBeGreaterThan(Date.UTC(2020));
  });
});

// Needs the real programs: set SKYNET_POSTGRES_BIN_DIR to their folder.
/**
 * Run SQL on a server that asks for no password, and return its raw answer. The Postgres of the app has no psql.
 * It fails when the connection ends before the full answer. On Windows the server can reset a connection that it
 * ends, so this client is the side that ends it.
 */
function query(port: number, sql: string): Promise<string> {
  const packet = (type: string, body: Buffer) => {
    const size = Buffer.alloc(4);
    size.writeInt32BE(body.length + 4);
    return Buffer.concat([Buffer.from(type), size, body]);
  };
  return new Promise((resolve, reject) => {
    // Protocol 3.0.
    const hello = Buffer.concat([Buffer.from([0, 3, 0, 0]), Buffer.from("user\0skynet\0database\0postgres\0\0")]);
    const socket = net.connect(port, "127.0.0.1", () => socket.write(packet("", hello)));
    let rest = Buffer.alloc(0);
    let answer = "";
    let ready = 0;
    socket.on("data", (data: Buffer) => {
      rest = Buffer.concat([rest, data]);
      while (rest.length >= 5 && rest.length > rest.readInt32BE(1)) {
        const end = rest.readInt32BE(1) + 1;
        const type = String.fromCharCode(rest[0]);
        answer += rest.toString("utf8", 5, end);
        rest = rest.subarray(end);
        // "Z": the server is ready for a query, first after the login and then after the answer.
        if (type !== "Z") continue;
        if (++ready === 1) socket.write(packet("Q", Buffer.from(`${sql}\0`)));
        else {
          resolve(answer);
          socket.end(packet("X", Buffer.alloc(0)));
        }
      }
    });
    const fail = (why: string) => reject(new Error(`${why} before the full answer: ${JSON.stringify(answer)}`));
    socket.on("error", (err) => fail(err.message));
    socket.on("close", () => fail("The connection ended"));
  });
}

describe.runIf(process.platform === "win32" && process.env[PG_BIN_ENV])("real Postgres on Windows", () => {
  const realDeps = (): NativePostgresDeps => ({
    binDir: process.env[PG_BIN_ENV] as string,
    env: Object.fromEntries(Object.entries(process.env).filter((e): e is [string, string] => e[1] !== undefined)),
    logFile: path.join(state, "postgres.log"),
    run: runPostgresProgram,
    processInfo: windowsProcessInfo,
    log: (line) => logs.push(line),
  });

  // The second name needs a Windows code page that has its letters, for example 1252.
  it.each(["plain", "José Núñez"])("starts, survives pg_ctl, takes a new password, and stops in the folder %s", { timeout: 300_000 }, async (user) => {
    state = path.join(state, user);
    fs.mkdirSync(state);
    dataDir = path.join(state, "postgres");
    const real = realDeps();
    const serverPid = () => Number(fs.readFileSync(pidFile(), "utf8").split(/\r?\n/)[0]);
    expect(await startNativePostgres(real, state, PASSWORD)).toMatch(/@127\.0\.0\.1:481\d\d\/postgres$/);
    const first = serverPid();
    expect((await windowsProcessInfo(first))?.name).toBe("postgres.exe");
    // The second start finds the server of a crashed session, stops it and sets the new password.
    await startNativePostgres(real, state, "f".repeat(48));
    expect(serverPid()).not.toBe(first);
    expect(await windowsProcessInfo(first)).toBeNull();
    const second = serverPid();
    await stopNativePostgres(real, state);
    expect(await windowsProcessInfo(second)).toBeNull();
    expect(fs.existsSync(pidFile())).toBe(false);
    console.log(`ICU in use: ${!logs.some((line) => line.includes("no ICU"))}`);
  });

  it("keeps the user's data out of the log when a statement fails", { timeout: 300_000 }, async () => {
    const real = realDeps();
    await startNativePostgres(real, state, PASSWORD);
    fs.writeFileSync(path.join(dataDir, "pg_hba.conf"), "host all all 127.0.0.1/32 trust\n");
    const port = Number(new URL(await startNativePostgres(real, state, PASSWORD)).port);
    try {
      await query(port, "CREATE TABLE t (v text PRIMARY KEY); INSERT INTO t VALUES ('private-row')");
      expect(await query(port, "INSERT INTO t VALUES ('private-row')")).toContain("(v)=(private-row) already exists");
      expect(await query(port, "SELECT 'private-row'::int")).toContain('type integer: "private-row"');
    } finally {
      await stopNativePostgres(real, state);
    }
    const log = fs.readFileSync(real.logFile, "utf8");
    expect(log).toContain("database system is ready");
    expect(log).not.toContain("private-row");
    // The server writes this line only when one of its processes crashes.
    expect(log).not.toMatch(/server process \(PID/);
  });

  it("ends the real initdb at a quit", { timeout: 60_000 }, async () => {
    const pg = new NativePostgres(realDeps(), state);
    const start = pg.start(PASSWORD).catch((err: Error) => err.message);
    const fresh = path.join(state, "postgres.new");
    // The second initdb makes this folder.
    await vi.waitFor(() => expect(fs.existsSync(fresh)).toBe(true), { timeout: 30_000, interval: 10 });
    const quitAt = Date.now();
    await pg.stop();
    expect(Date.now() - quitAt).toBeLessThan(4_500);
    expect(await start).toBe("Skynet quits.");
    expect(fs.existsSync(path.join(state, "postgres-init.pw"))).toBe(false);
    // No program writes there after the quit.
    fs.rmSync(fresh, { recursive: true, maxRetries: 5 });
    await new Promise((r) => setTimeout(r, 1000));
    expect(fs.existsSync(fresh)).toBe(false);
  });
});

describe("stop", () => {
  it("stops the server cleanly, and a second stop does nothing", async () => {
    await startNativePostgres(deps(), state, PASSWORD);
    calls = [];
    await stopNativePostgres(deps(), state);
    await stopNativePostgres(deps(), state);
    expect(calls.map((c) => c.args)).toEqual([["stop", "-D", dataDir, "-m", "fast", "-w", "-t", "30"]]);
    expect(live.size).toBe(0);
  });

  it("does nothing before the first start", async () => {
    await stopNativePostgres(deps(), state);
    expect(calls).toEqual([]);
  });

  it("uses the immediate mode when the fast stop fails, then reports a server that stays", async () => {
    await startNativePostgres(deps(), state, PASSWORD);
    calls = [];
    intercept = (c) => (c.args.includes("fast") ? { code: 1, stdout: "", stderr: "server does not shut down" } : null);
    await stopNativePostgres(deps(), state);
    expect(live.size).toBe(0);
    await startNativePostgres(deps(), state, PASSWORD);
    intercept = (c) => (c.args[0] === "stop" ? { code: 1, stdout: "", stderr: "server does not shut down" } : null);
    await expect(stopNativePostgres(deps(), state)).rejects.toThrow(/could not stop its Postgres/);
  });
});

describe("helpers", () => {
  it("finds the programs in the app, and takes the environment folder only in development", () => {
    const env = { [PG_BIN_ENV]: "/dev/pg/bin" };
    expect(postgresBinDir("/res", false, env)).toBe("/dev/pg/bin");
    expect(postgresBinDir("/res", true, env)).toBe(path.join("/res", "postgres", "bin"));
    expect(postgresBinDir("/res", false, {})).toBe(path.join("/res", "postgres", "bin"));
  });

  it("escapes the password in the URL", () => {
    expect(nativeDatabaseUrl("p@ss/1", 48140)).toBe("postgresql://skynet:p%40ss%2F1@127.0.0.1:48140/postgres");
  });

  it("makes the verifier of the RFC 7677 example", () => {
    // The password and salt of the RFC. This server key gives the server signature that the RFC prints.
    const [, , keys] = scramVerifier("pencil", Buffer.from("W22ZaJ0SNY7soEsUEjb6gQ==", "base64")).split("$");
    expect(keys).toBe("WG5d8oPm3OtcPnkdi4Uo7BkeZkBFzpcXkuLmtbsT4qY=:wfPLwcE6nTWhTAmQ7tl2KeoiWGPlZqQxSrmfPwDl2dU=");
  });
});
