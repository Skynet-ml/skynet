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
    heavy: [],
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
    slowSteps: { thresholdMs: 1000, count: 1, slowest: [{ name: "git.status", milliseconds: 1500.4, at: "2026-01-01T09:31:00Z" }], frequent: [] },
    computer: {
      cpu: 20,
      cores: 8,
      memoryFreeBytes: 1024 ** 2,
      memoryTotalBytes: 2 * 1024 ** 2,
      diskFreeBytes: null,
      diskTotalBytes: null,
      disks: [{ mount: "private-disk", label: null, freeBytes: 1024 ** 2, totalBytes: 3 * 1024 ** 2, storage: true }],
      heat: "fair",
      diskLow: false,
      shortOf: ["memory"],
      power: { onBattery: false, charge: 80, lowPowerMode: true },
    },
    monitor: { state: "degraded", restarts: 2, sampledAt: null },
  });
  assert.match(report, /Computer: 20% CPU, 8 cores, 1 MB of 2 MB memory free\nDisk with the chats: 1 MB of 3 MB free\nHeat: fair\nShort of: memory\nPower: mains, low power mode/);
  assert.match(report, /Monitor: degraded, 2 restarts/);
  assert.match(report, /Slow steps: 1\n- git\.status: 1500 ms, 2026-01-01T09:31:00Z/);
  assert.match(report, /Codex: 1\.3% CPU, 10 MB/);
  assert.match(report, /- 2x, last 2026-01-01T09:30:00Z/);
  assert.match(report, /- git\.status: 3x, last 2026-01-01T09:31:00Z/);
  assert.doesNotMatch(report, /private-command|private-disk|secret-log|secret-error/);
});
