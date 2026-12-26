import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  nativeDatabaseUrl,
  PG_BIN_ENV,
  postgresBinDir,
  scramVerifier,
  startNativePostgres,
  stopNativePostgres,
  type NativePostgresDeps,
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
let live: Map<number, { name: string; startedAtMs: number }>;
let busyPorts: Set<number>;
let initMajor: string;
let passwordFileText: string;
/** Replaces the fake answer of one program call. */
let intercept: (call: Call) => { code: number; stdout: string; stderr: string } | null;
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
    const answer = intercept(call);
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

afterEach(() => fs.rmSync(state, { recursive: true, force: true }));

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
    expect(calls[0].args).toEqual(expect.arrayContaining(["--auth=scram-sha-256", "--encoding=UTF8", "--locale=C"]));
    expect(passwordFileText).toBe(`${PASSWORD}\n`);
    expect(fs.readdirSync(state).sort()).toEqual(["postgres", "postgres-password.sha256"]);
  });

  it("listens only on 127.0.0.1", async () => {
    await startNativePostgres(deps(), state, PASSWORD);
    const args = ran("pg_ctl", "start")[0].args;
    expect(args[args.indexOf("-o") + 1]).toBe("-p 48140 -c listen_addresses=127.0.0.1 -c unix_socket_directories=");
  });

  it("starts the server with no output pipe and without the user's own Postgres settings", async () => {
    await startNativePostgres(deps(), state, PASSWORD);
    expect(ran("pg_ctl", "start")[0].opts.ignoreOutput).toBe(true);
    for (const call of calls) expect(call.opts.env).toEqual({ PATH: "/usr/bin" });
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
    expect(fs.readdirSync(state)).toEqual([]);
  });

  it("refuses programs of another major version", async () => {
    initMajor = "17";
    await expect(startNativePostgres(deps(), state, PASSWORD)).rejects.toThrow(/from Postgres 17/);
    expect(fs.existsSync(dataDir)).toBe(false);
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
    ["another program", { name: "chrome.exe", startedAtMs: NOW_S * 1000 - 300 }, null],
    ["another Postgres that started later", { name: "postgres.exe", startedAtMs: NOW_S * 1000 + 3_600_000 }, null],
    ["a Postgres that started long before", { name: "postgres.exe", startedAtMs: NOW_S * 1000 - 3_600_000 }, null],
    ["a Postgres of another data folder", { name: "postgres.exe", startedAtMs: NOW_S * 1000 - 300 }, "other-data"],
  ])("never signals %s that has the pid now", async (_what, info, folder) => {
    await usedCluster();
    live.set(77, info);
    writePid(77, folder ? path.join(state, folder) : dataDir);
    await stopNativePostgres(deps(), state);
    expect(calls).toEqual([]);
    expect(live.has(77)).toBe(true);
    // The old file would stop the next start.
    expect(fs.existsSync(pidFile())).toBe(false);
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
