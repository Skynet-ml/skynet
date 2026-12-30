import assert from "node:assert/strict";
import { test } from "node:test";

import { reportText, withoutPrivateData } from "./report.ts";

test("private parts leave the error text", () => {
  const cases: [string, string][] = [
    ["Cannot read /Users/sample/work/plan.md", "Cannot read [path]"],
    ["Cannot read C:\\Users\\sample\\plan.md", "Cannot read [path]"],
    ["ENOENT: open '/Users/sample/My Work/a.md'", "ENOENT: open [text]"],
    ["No access for sample@example.com", "No access for [email]"],
    ["GET https://example.com/a?key=1 failed", "GET [url] failed"],
    ["Refused by 192.168.1.20", "Refused by [address]"],
    ["Bad header Authorization: Bearer abc.def", "Bad header Authorization [secret]"],
    ["Env ACCESS_TOKEN=abc is old", "Env ACCESS_TOKEN [secret]"],
    ["Env API_KEY_OLD: abc", "Env API_KEY_OLD [secret]"],
    ["Bad accessToken=abc", "Bad accessToken [secret]"],
    ['Sent {"client_secret":"abc"}', 'Sent {"client_secret [secret]'],
    ["Cannot read /Users/sample/My Old Work/a b.md: not found", "Cannot read [path]: not found"],
    ["Cannot read C:\\Users\\Sample Person\\a.md", "Cannot read [path]"],
    ["Set-Cookie: a=one; b=two, c=three", "Set-Cookie [secret]"],
    ["Invalid credentials password: abc", "Invalid credentials [secret]"],
    ["Cannot open /a/b c password: abc", "Cannot open [path] [secret]"],
    ["Cannot open /a/b x-api-key: abc", "Cannot open [path] [secret]"],
    ["GET https://example.com/a?token=abc failed", "GET [url] [secret]"],
    ["Refused password: abc\nTry again", "Refused password [secret]\nTry again"],
    ["Bad key sk-sample0123456789", "Bad key [secret]"],
    ["Chat 0f8c2d1e-7a5b-4c3d-9e2f-1a2b3c4d5e6f is closed", "Chat [id] is closed"],
    ["The agent didn't answer and can't start", "The agent didn't answer and can't start"],
  ];
  for (const [input, expected] of cases) assert.equal(withoutPrivateData(input), expected);
});

test("the report leaves out commands and logs", () => {
  const report = reportText({
    checkedAt: "2026-01-01T10:00:00Z",
    service: { version: "1.0.0", system: "macOS 27", pid: 1, startedAt: "2026-01-01T09:00:00Z" },
    processes: [
      {
        pid: 2,
        name: "Codex",
        command: "codex --cd /private-command",
        cpu: 1.25,
        memoryBytes: 1024 ** 2 * 10,
        canStop: true,
      },
    ],
    samples: [],
    errors: [{ id: "1", message: "Failed at /a/b", count: 2, lastAt: "2026-01-01T09:30:00Z" }],
    logs: [{ id: "1", at: "2026-01-01T09:30:00Z", level: "info", message: "secret-log" }],
  });
  assert.match(report, /Codex: 1\.3% CPU, 10 MB/);
  assert.match(report, /Failed at \[path\] \(2x/);
  assert.doesNotMatch(report, /private-command|secret-log/);
});
