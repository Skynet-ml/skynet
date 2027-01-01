import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { buildLogReport, redact, tailLines } from "../src/main/log-report";

let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "log-report-"));
});

afterEach(() => {
  fs.rmSync(dir, { recursive: true, force: true });
});

/** Four times the text takes 4 times as long in linear time, and 16 times as long in quadratic time. */
const MAX_GROWTH = 8;

/** How many times longer `work` takes for a line that is 4 times as long. */
function growth(work: (line: string) => unknown, seed: string): number {
  const short = seed.repeat(Math.ceil(4_096 / seed.length));
  const long = short.repeat(4);
  const time = (line: string) => {
    const start = performance.now();
    work(line);
    return performance.now() - start;
  };
  // The first calls also compile the patterns.
  time(short);
  time(long);
  // Other programs only add time, so the shortest time is the best one. More rounds run only while the result is too high.
  let shortMs = Infinity;
  let longMs = Infinity;
  for (let round = 1; round <= 20 && (round <= 3 || longMs / shortMs >= MAX_GROWTH); round++) {
    shortMs = Math.min(shortMs, time(short));
    longMs = Math.min(longMs, time(long));
  }
  return longMs / shortMs;
}

describe("tailLines", () => {
  it("returns the last lines and drops the cut first line", () => {
    const file = path.join(dir, "a.log");
    fs.writeFileSync(file, Array.from({ length: 1000 }, (_, i) => `line ${i}`).join("\n") + "\n");
    const lines = tailLines(file, 5, 200);
    expect(lines).toEqual(["line 995", "line 996", "line 997", "line 998", "line 999"]);
    expect(tailLines(file, 1000, 50).every((l) => /^line \d+$/.test(l))).toBe(true);
  });

  it("returns nothing for a missing file", () => {
    expect(tailLines(path.join(dir, "missing.log"))).toEqual([]);
  });
});

describe("redact", () => {
  it("masks URL passwords, bearer tokens and secret-named values", () => {
    const out = redact(
      "url=postgresql://skynet:hunter2pass@127.0.0.1:48140/skynet\n" +
        "Authorization: Bearer abcdefghijklmnop\n" +
        'SKYNET_PG_PASSWORD=s3cret API_KEY: sk-live-1 token="tok123"',
    );
    expect(out).not.toMatch(/hunter2pass|abcdefghijklmnop|s3cret|sk-live-1|tok123/);
    expect(out).toContain("postgresql://skynet:***@127.0.0.1:48140/skynet");
  });

  it("masks the password in the Postgres socket URL", () => {
    const out = redact("url=postgresql://skynet:hunter2pass@/skynet?host=/Users/a/Library/Application Support/Skynet/pg");
    expect(out).not.toContain("hunter2pass");
    expect(out).toContain("postgresql://skynet:***@/skynet?host=");
  });

  it("masks every cookie in a Cookie header", () => {
    const out = redact("Cookie: a=1; skynet_session=abc123def456; theme=dark");
    expect(out).toBe("Cookie: ***");
  });

  it("masks an Authorization header with any scheme", () => {
    const out = redact("Authorization: token ghp_abcdefghijklmnopqrstuvwxyz0123456789");
    expect(out).toBe("Authorization: ***");
  });

  it("masks bare tokens that carry no name", () => {
    const jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.c2lnbmF0dXJlLXZhbHVl";
    const text = [
      "using sk-ant-api03-AbCdEf123456_xyz",
      "pushed with ghs_AbCdEf1234567890 and gho_ZyXwVu0987654321",
      `session ${jwt} ok`,
      "slack xoxb-1234567890-abcdefgh",
    ].join("\n");
    const out = redact(text);
    expect(out).not.toMatch(/sk-ant|ghs_|gho_|eyJ|xoxb-/);
    expect(out).toContain("session *** ok");
  });

  it("masks URL query values", () => {
    const out = redact("GET /auth/callback?code=abc123&state=xyz789 200");
    expect(out).toBe("GET /auth/callback?code=***&state=*** 200");
  });

  it("masks a quoted secret up to its closing quote", () => {
    expect(redact('password = "two words" next')).toBe('password = "***" next');
    expect(redact(`{"api_key": 'a b c'}`)).toBe(`{"api_key": '***'}`);
    expect(redact('password="no closing quote\nnext line')).toBe('password="***"\nnext line');
    expect(redact('token="a\\"b c" end')).toBe('token="***" end');
    expect(redact('password="abc\\\nnext')).toBe('password="***"\nnext');
    expect(redact('password="abc\\')).toBe('password="***"');
  });

  it("masks an Authorization header with a quoted name", () => {
    expect(redact("{'Authorization': 'Basic dXNlcjpwYXNzd29yZA=='}")).toBe("{'Authorization': ***");
    expect(redact('{"Authorization": "token abc123SECRET"}')).toBe('{"Authorization": ***');
  });

  it("masks a quoted secret that holds an escaped quote", () => {
    const out = redact('{"password": "a b\\"c d", "user": "x"}');
    expect(out).toBe('{"password": "***", "user": "x"}');
  });

  it("masks a URL password with an empty user or an @ inside", () => {
    expect(redact("redis://:SECRETPW@h:6379")).toBe("redis://:***@h:6379");
    expect(redact("postgresql://u:pa@ss@h/db")).toBe("postgresql://u:***@h/db");
  });

  it("masks a fine-grained GitHub token", () => {
    expect(redact("github_pat_11ABCDEFG0123456789_abcdefghijklmnop")).toBe("***");
  });

  it("masks email addresses", () => {
    const out = redact("Notification email sent to jane.doe+tag@mail.example.co.uk");
    expect(out).toBe("Notification email sent to ***@***");
  });

  it("keeps the names in KeyError and other words that only contain key", () => {
    expect(redact("KeyError: 'DATABASE_URL'")).toBe("KeyError: 'DATABASE_URL'");
    expect(redact("KeyError: SKYNET_PORT")).toBe("KeyError: SKYNET_PORT");
    expect(redact("keyboard: layout us")).toBe("keyboard: layout us");
  });

  // A slow or busy computer must not fail these tests, so they compare two lengths and have no time limit in ms.
  it.each([
    "eyJ-", "eyJa.", "eyJa.a.", "sk-", ".sk-a", "ghp_", "github_pat_", "xoxb-", "bearer ", "bearer a",
    "a@", "a@a.", "a@a-", "key=", "key='", 'key="a\\', "x_key: ", "a://", "a://a:", "a://:a", "?a=", "&",
    "cookie:", "authorization: ", "a", "a.", "a-", "?", "?a", "key", "a_", "%",
  ])("redacts a long line of %j in linear time", { timeout: 120_000 }, (seed) => {
    expect(growth(redact, seed)).toBeLessThan(MAX_GROWTH);
  });

  it("finds a pattern that takes quadratic time", { timeout: 120_000 }, () => {
    expect(growth((line) => line.replace(/a+b/g, ""), "a")).toBeGreaterThan(MAX_GROWTH);
  });

  it("does not change a long line of JWT starts", () => {
    const line = "eyJ-".repeat(12_288);
    expect(redact(line)).toBe(line);
  });

  it("keeps ordinary log text", () => {
    const text = "2026-11-28T01:30:34Z state error (postgres): Postgres was not ready after 90 s";
    expect(redact(text)).toBe(text);
  });
});

describe("buildLogReport", () => {
  it("includes the error, the step and the step's own log", () => {
    fs.writeFileSync(path.join(dir, "desktop.log"), "state starting (api)\nstate error (api): boom\n");
    fs.writeFileSync(path.join(dir, "api.log"), "Traceback\nValueError: bad\n");
    const report = buildLogReport({
      logsDir: dir,
      home: "/Users/jane",
      version: "0.1.0",
      platform: "darwin 25.6.0",
      step: "api",
      error: "boom",
    });
    expect(report).toContain("Failed step: api");
    expect(report).toContain("Error: boom");
    expect(report).toContain("--- desktop.log (last 2 lines) ---");
    expect(report).toContain("--- api.log (last 2 lines) ---\nTraceback\nValueError: bad");
  });

  it.each(["win32 10.0.26100 x64", "linux 6.8.0 x64"])("includes the Postgres log on %s, without the statement of a PANIC", (platform) => {
    fs.writeFileSync(
      path.join(dir, "postgres.log"),
      "\tcut statement\nFATAL:  could not map memory\n2027-01-15 08:00:00.000 UTC [77] STATEMENT:  INSERT INTO t VALUES ('private\n\tprompt')\n",
    );
    const report = buildLogReport({ logsDir: dir, home: "/Users/jane", version: "0.1.0", platform, step: "postgres" });
    expect(report).toContain("--- postgres.log (last 1 lines) ---\nFATAL:  could not map memory");
    expect(report).not.toMatch(/cut|private|prompt/);
  });

  it("has no Postgres log on a Mac", () => {
    const report = buildLogReport({ logsDir: dir, home: "/Users/jane", version: "0.1.0", platform: "darwin", step: "postgres" });
    expect(report).not.toContain("postgres.log");
  });

  it("adds only desktop.log for a step without its own log", () => {
    const report = buildLogReport({
      logsDir: dir,
      home: "/Users/jane",
      version: "0.1.0",
      platform: "darwin",
      step: "postgres",
      error: "not ready",
    });
    expect(report).toContain("--- desktop.log (last 0 lines) ---\n(empty or missing)");
    expect(report).not.toContain("api.log");
  });

  it.each([
    ["a Mac", "darwin", "/Users/jane.doe", "/"],
    ["Linux", "linux", "/home/jane.doe", "/"],
    ["Windows", "win32", "C:\\Users\\Jane.Doe", "\\"],
    ["Windows with another disk", "win32", "D:\\People\\Jane.Doe", "\\"],
  ])("hides the home folder on %s", (_system, platform, home, slash) => {
    fs.writeFileSync(path.join(dir, "desktop.log"), `opened ${home}${slash}project\n`);
    const report = buildLogReport({ logsDir: dir, home, version: "0.1.0", platform, error: `no file ${home}${slash}app.json` });
    expect(report).not.toMatch(/jane/i);
    expect(report).toContain(`opened ~${slash}project`);
    expect(report).toContain(`Error: no file ~${slash}app.json`);
  });
});
