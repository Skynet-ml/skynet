import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { execFileSync, spawn } from "node:child_process";
import { DEV_SECRETS_FILE, ensurePrivateDir, LEGACY_SECRETS_FILE, loadDevSecrets, loadOrCreateSecrets, SECRETS_FILE, type SecretsCipher, STACK_SECRETS_FILE, writeStackSecrets } from "../src/main/secrets";
import { buildChildEnv } from "../src/main/shell-env";
import { PG_PASSWORD_VAR, PG_VOLUME, pgContainer, pgVolume, setPasswordArgs, usePostgresNames } from "../src/main/postgres";

let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-secrets-"));
});

afterEach(() => {
  fs.rmSync(dir, { recursive: true, force: true });
});

/** Windows has no such modes; the profile folder is private there. */
const expectMode = (file: string, mode: number) => {
  if (process.platform !== "win32") expect(fs.statSync(file).mode & 0o777).toBe(mode);
};

describe.skipIf(process.platform === "win32")("loadOrCreateSecrets", () => {
  it("creates a 0600 JSON file and reuses it on the next launch", () => {
    const data = path.join(dir, "Skynet");
    const first = loadOrCreateSecrets(data);
    expect(first.created).toBe(true);
    expect(first.replacedLegacy).toBe(false);
    const file = path.join(data, SECRETS_FILE);
    expectMode(file, 0o600);
    expectMode(data, 0o700);
    expect(JSON.parse(fs.readFileSync(file, "utf8"))).toEqual(first.secrets);
    for (const value of Object.values(first.secrets)) expect(value.length).toBeGreaterThanOrEqual(32);

    const second = loadOrCreateSecrets(data);
    expect(second).toEqual({ secrets: first.secrets, created: false, replacedLegacy: false });
  });

  it("does not use the keychain", () => {
    const source = fs.readFileSync(path.join(__dirname, "..", "src", "main", "secrets.ts"), "utf8");
    expect(source).not.toMatch(/from "electron"/);
    expect(source).not.toMatch(/safeStorage\./);
  });

  it("replaces a legacy secrets.bin without reading it", () => {
    const legacy = path.join(dir, LEGACY_SECRETS_FILE);
    fs.writeFileSync(legacy, Buffer.from("v10-not-decryptable-here"), { mode: 0o600 });
    const result = loadOrCreateSecrets(dir);
    expect(result.created).toBe(true);
    expect(result.replacedLegacy).toBe(true);
    expect(fs.existsSync(legacy)).toBe(false);
    expect(fs.existsSync(path.join(dir, SECRETS_FILE))).toBe(true);
  });

  it("tightens a widened file mode", () => {
    loadOrCreateSecrets(dir);
    const file = path.join(dir, SECRETS_FILE);
    fs.chmodSync(file, 0o644);
    loadOrCreateSecrets(dir);
    expectMode(file, 0o600);
  });

  it("refuses an incomplete file and keeps it", () => {
    const file = path.join(dir, SECRETS_FILE);
    fs.writeFileSync(file, JSON.stringify({ pgPassword: "short" }), { mode: 0o600 });
    expect(() => loadOrCreateSecrets(dir)).toThrow(/incomplete/);
    expect(fs.readFileSync(file, "utf8")).toContain("short");
  });

  it("refuses a corrupt or empty file with its path and a recovery hint, and keeps it", () => {
    const file = path.join(dir, SECRETS_FILE);
    for (const content of ["", "{not json"]) {
      fs.writeFileSync(file, content, { mode: 0o600 });
      let message = "";
      try {
        loadOrCreateSecrets(dir);
      } catch (err) {
        message = (err as Error).message;
      }
      expect(message).toContain(file);
      expect(message).toContain("cannot be read");
      expect(message).toMatch(/remove .*secrets\.json/);
      expect(fs.readFileSync(file, "utf8")).toBe(content);
    }
  });

  it("narrows an existing data folder to 0700", () => {
    const data = path.join(dir, "Skynet");
    fs.mkdirSync(data, { mode: 0o755 });
    fs.chmodSync(data, 0o755);
    loadOrCreateSecrets(data);
    expectMode(data, 0o700);
  });

  it("ignores a stale temp file from a crashed write", () => {
    fs.writeFileSync(path.join(dir, `${SECRETS_FILE}.tmp`), "{");
    expect(loadOrCreateSecrets(dir).created).toBe(true);
    expect(fs.existsSync(path.join(dir, `${SECRETS_FILE}.tmp`))).toBe(false);
  });
});

describe("loadOrCreateSecrets on Windows", () => {
  // Stands in for Electron's safeStorage (DPAPI), which needs a running app.
  const cipher: SecretsCipher = {
    encryptString: (text) => Buffer.from(Buffer.from(`v10${text}`).map((byte) => byte ^ 0x5a)),
    decryptString: (data) => {
      const text = Buffer.from(data.map((byte) => byte ^ 0x5a)).toString("utf8");
      if (!text.startsWith("v10")) throw new Error("cannot decrypt");
      return text.slice(3);
    },
  };

  it("keeps no secret in plain text and reads the file again", () => {
    const first = loadOrCreateSecrets(dir, cipher, "win32");
    expect(first.created).toBe(true);
    const text = fs.readFileSync(path.join(dir, SECRETS_FILE), "utf8");
    expect(Object.keys(JSON.parse(text))).toEqual(["dpapi"]);
    for (const value of Object.values(first.secrets)) {
      expect(text).not.toContain(value);
      expect(Buffer.from(JSON.parse(text).dpapi, "base64").toString("latin1")).not.toContain(value);
    }
    expect(loadOrCreateSecrets(dir, cipher, "win32")).toEqual({ secrets: first.secrets, created: false, replacedLegacy: false });
  });

  it("writes nothing without a cipher or when the encryption fails", () => {
    expect(() => loadOrCreateSecrets(dir, null, "win32")).toThrow(/cannot encrypt/);
    const broken = { ...cipher, encryptString: () => { throw new Error("no DPAPI"); } };
    expect(() => loadOrCreateSecrets(dir, broken, "win32")).toThrow(/no DPAPI/);
    expect(fs.readdirSync(dir)).toEqual([]);
  });

  it("refuses and keeps a file that it cannot decrypt, also one in plain text", () => {
    const file = path.join(dir, SECRETS_FILE);
    for (const content of ['{"dpapi":"AAAA"}', '{"pgPassword":"plain"}']) {
      fs.writeFileSync(file, content);
      expect(() => loadOrCreateSecrets(dir, cipher, "win32")).toThrow(/cannot be read/);
      expect(fs.readFileSync(file, "utf8")).toBe(content);
    }
  });
});

describe("ensurePrivateDir", () => {
  it("creates a missing folder as 0700 and narrows a wider one", () => {
    const fresh = path.join(dir, "a", "b");
    ensurePrivateDir(fresh);
    expectMode(fresh, 0o700);
    fs.chmodSync(fresh, 0o775);
    ensurePrivateDir(fresh);
    expectMode(fresh, 0o700);
  });

  it("is called for the data folder before any other folder is made in it", () => {
    const index = fs.readFileSync(path.join(__dirname, "..", "src", "main", "index.ts"), "utf8");
    const first = index.indexOf("ensurePrivateDir(dataDir);");
    expect(first).toBeGreaterThan(0);
    expect(first).toBeLessThan(index.indexOf("fs.mkdirSync(logsDir"));
  });
});

describe("setPasswordArgs", () => {
  it("passes the password by environment name, never in argv", () => {
    const args = setPasswordArgs();
    expect(args.slice(0, 4)).toEqual(["exec", "-e", PG_PASSWORD_VAR, "skynet-local-postgres"]);
    const script = args[args.length - 1];
    expect(script).toContain(`\\getenv pw ${PG_PASSWORD_VAR}`);
    expect(script).toContain("ALTER ROLE CURRENT_USER PASSWORD :'pw';");
    expect(script).toContain("ON_ERROR_STOP=1");
  });
});

describe("pgVolume", () => {
  it("uses the default, or a plain volume name from SKYNET_DESKTOP_PG_VOLUME", () => {
    expect(pgVolume({})).toBe(PG_VOLUME);
    expect(pgVolume({ SKYNET_DESKTOP_PG_VOLUME: "skynet-e2e.vol_1" })).toBe("skynet-e2e.vol_1");
  });

  it("gives the staging app its own container and volume", () => {
    try {
      usePostgresNames(true);
      expect(pgContainer()).toBe("skynet-local-postgres-staging");
      expect(pgVolume({})).toBe(`${PG_VOLUME}-staging`);
      expect(pgVolume({ SKYNET_DESKTOP_PG_VOLUME: "skynet-e2e" })).toBe("skynet-e2e");
    } finally {
      usePostgresNames(false);
    }
    expect(pgContainer()).toBe("skynet-local-postgres");
    expect(pgVolume({})).toBe(PG_VOLUME);
  });

  it("refuses a path, so no host folder is bind-mounted", () => {
    for (const bad of ["/etc", "./data", "../x", "a/b", "-v"]) {
      expect(() => pgVolume({ SKYNET_DESKTOP_PG_VOLUME: bad })).toThrow(/not a Docker volume name/);
    }
  });
});

describe("loadDevSecrets", () => {
  it("reads only the dictation key, and nothing without the file", () => {
    expect(loadDevSecrets(dir)).toEqual({});
    fs.writeFileSync(path.join(dir, DEV_SECRETS_FILE), JSON.stringify({ SONIOX_API_KEY: "dev-key", REMOTE_DB_URL: "other" }));
    expect(loadDevSecrets(dir)).toEqual({ SONIOX_API_KEY: "dev-key" });
  });
});

describe("writeStackSecrets", () => {
  const values = { REMOTE_DB_URL: "postgresql://skynet:pg-probe@/skynet", BACKEND_AUTH_SECRET: "b".repeat(64), AUTH_SECRET: "a".repeat(64) };

  it("writes the stack's secrets to a 0600 file and replaces it on the next start", () => {
    const data = path.join(dir, "Skynet");
    const file = writeStackSecrets(data, values);
    expect(file).toBe(path.join(data, STACK_SECRETS_FILE));
    expectMode(file, 0o600);
    expectMode(data, 0o700);
    expect(JSON.parse(fs.readFileSync(file, "utf8"))).toEqual(values);
    writeStackSecrets(data, { ...values, AUTH_SECRET: "c".repeat(64) });
    expect(JSON.parse(fs.readFileSync(file, "utf8")).AUTH_SECRET).toBe("c".repeat(64));
    expect(fs.readdirSync(data)).toEqual([STACK_SECRETS_FILE]);
  });

  it.skipIf(process.platform !== "darwin")("leaves no secret in a child's environment as ps -E (KERN_PROCARGS2) shows it", async () => {
    const file = writeStackSecrets(dir, values);
    const env = buildChildEnv({ PATH: "/usr/bin:/bin", HOME: dir }, { APP_SECRETS_FILE: file });
    // Node, not /bin/sleep: ps -E shows no environment for a platform binary.
    const child = spawn(process.execPath, ["-e", "setTimeout(() => {}, 30000)"], { env, stdio: "ignore" });
    try {
      await new Promise((resolve) => child.once("spawn", resolve));
      const seen = execFileSync("ps", ["-E", "-ww", "-p", String(child.pid), "-o", "command="], { encoding: "utf8" });
      expect(seen).toContain(`APP_SECRETS_FILE=${file}`);
      for (const value of Object.values(values)) expect(seen).not.toContain(value);
      expect(seen).not.toContain("pg-probe");
    } finally {
      child.kill();
    }
  });
});
