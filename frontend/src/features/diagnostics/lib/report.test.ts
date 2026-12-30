import assert from "node:assert/strict";
import { test } from "node:test";

import { reportText } from "./report.ts";

test("the report leaves out commands, logs and error texts", () => {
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
    errors: [
      { id: "1", message: "secret-error", count: 2, lastAt: "2026-01-01T09:30:00Z" },
      {
        id: "2",
        code: "git.status",
        message: "secret-error",
        count: 3,
        lastAt: "2026-01-01T09:31:00Z",
      },
    ],
    logs: [{ id: "1", at: "2026-01-01T09:30:00Z", level: "info", message: "secret-log" }],
  });
  assert.match(report, /Codex: 1\.3% CPU, 10 MB/);
  assert.match(report, /- 2x, last 2026-01-01T09:30:00Z/);
  assert.match(report, /- git\.status: 3x, last 2026-01-01T09:31:00Z/);
  assert.doesNotMatch(report, /private-command|secret-log|secret-error/);
});
