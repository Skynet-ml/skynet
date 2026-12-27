import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";

const SOURCE = path.join(import.meta.dirname, "generate.sh");

/** Copies generate.sh to a temporary ios folder with the given scripts, and runs it there. */
function generate(t, scripts, { xcodegen = true, mode = 0o755 } = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ios-generate-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const ios = path.join(root, "ios");
  const bin = path.join(root, "bin");
  fs.mkdirSync(path.join(ios, "scripts/generate.d"), { recursive: true });
  fs.mkdirSync(bin);
  fs.copyFileSync(SOURCE, path.join(ios, "scripts/generate.sh"));
  for (const [name, body] of Object.entries(scripts)) {
    fs.writeFileSync(path.join(ios, "scripts/generate.d", name), `#!/bin/bash\n${body}\n`, { mode });
  }
  if (xcodegen) fs.writeFileSync(path.join(bin, "xcodegen"), '#!/bin/bash\necho "xcodegen $*" >>log\n', { mode: 0o755 });
  const result = spawnSync("bash", [path.join(ios, "scripts/generate.sh")], {
    encoding: "utf8",
    env: { ...process.env, PATH: `${bin}:/usr/bin:/bin` },
  });
  const log = path.join(ios, "log");
  return { ...result, log: fs.existsSync(log) ? fs.readFileSync(log, "utf8").trim().split("\n") : [] };
}

test("with no script it only makes the project", (t) => {
  const result = generate(t, { ".gitkeep": "" });
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(result.log, ["xcodegen generate"]);
});

test("the scripts run in name order in the ios folder, before XcodeGen", (t) => {
  const result = generate(t, { "20-b.sh": "echo b >>log", "10-a.sh": "cat; echo a >>log", "30-C.sh": "echo c >>log" });
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(result.log, ["a", "b", "c", "xcodegen generate"]);
});

test("the first failure stops the run and names the script", (t) => {
  const result = generate(t, { "10-a.sh": "exit 3", "20-b.sh": "echo b >>log" });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /10-a\.sh failed/);
  assert.deepEqual(result.log, []);
});

test("a script without the executable bit is a failure, not a silent skip", (t) => {
  const result = generate(t, { "10-a.sh": "echo a >>log" }, { mode: 0o644 });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /chmod \+x ios\/scripts\/generate\.d\/10-a\.sh/);
});

test("a missing XcodeGen gives a clear message after the scripts ran", (t) => {
  const result = generate(t, { "10-a.sh": "echo a >>log" }, { xcodegen: false });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /XcodeGen is missing.*brew install xcodegen/);
  assert.deepEqual(result.log, ["a"]);
});
