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

  it("redacts long lines in linear time", () => {
    const n = 48_000;
    const lines = ["a", "a.", "a-", "?", "?a", "key", "a_", "%", "sk-"].map((s) => s.repeat(n / s.length));
    const start = performance.now();
    for (const line of lines) redact(line);
    expect(performance.now() - start).toBeLessThan(1000);
  });

  it("redacts a long line of JWT starts in linear time", () => {
    const line = "eyJ-".repeat(12_288);
    const start = performance.now();
    expect(redact(line)).toBe(line);
    expect(performance.now() - start).toBeLessThan(100);
  });

  it("runs every pattern in linear time on 24 KB adversarial lines", () => {
    const seeds = [
      "eyJ-", "eyJa.", "eyJa.a.", "sk-", ".sk-a", "ghp_", "github_pat_", "xoxb-", "bearer ", "bearer a",
      "a@", "a@a.", "a@a-", "key=", "key='", 'key="a\\', "x_key: ", "a://", "a://a:", "a://:a", "?a=", "&",
      "cookie:", "authorization: ", "a.", "a-", "?", "key", "a_", "%",
    ];
    const start = performance.now();
    for (const seed of seeds) redact(seed.repeat(Math.ceil(24_576 / seed.length)));
    expect(performance.now() - start).toBeLessThan(1000);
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

  it("includes the Postgres log on Windows, without the statement of a PANIC", () => {
    fs.writeFileSync(
      path.join(dir, "postgres.log"),
      "\tcut statement\nFATAL:  could not map memory\n2027-01-15 08:00:00.000 UTC [77] STATEMENT:  INSERT INTO t VALUES ('private\n\tprompt')\n",
    );
    const platform = process.platform;
    Object.defineProperty(process, "platform", { value: "win32" });
    try {
      const report = buildLogReport({ logsDir: dir, version: "0.1.0", platform: "win32", step: "postgres" });
      expect(report).toContain("--- postgres.log (last 1 lines) ---\nFATAL:  could not map memory");
      expect(report).not.toMatch(/cut|private|prompt/);
    } finally {
      Object.defineProperty(process, "platform", { value: platform });
    }
  });

  it("has no Postgres log on a Mac", () => {
    const report = buildLogReport({ logsDir: dir, version: "0.1.0", platform: "darwin", step: "postgres" });
    expect(report).not.toContain("postgres.log");
  });

  it("adds only desktop.log for a step without its own log", () => {
    const report = buildLogReport({
      logsDir: dir,
      version: "0.1.0",
      platform: "darwin",
      step: "postgres",
      error: "not ready",
    });
    expect(report).toContain("--- desktop.log (last 0 lines) ---\n(empty or missing)");
    expect(report).not.toContain("api.log");
  });
});
