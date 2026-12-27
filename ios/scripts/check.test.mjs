import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";

const IPHONE = { name: "iPhone 17", udid: "NEW", state: "Shutdown" };
const DEVICES = {
  "com.apple.CoreSimulator.SimRuntime.iOS-17-5": [{ name: "iPhone 15", udid: "OLD", state: "Shutdown" }],
  "com.apple.CoreSimulator.SimRuntime.iOS-18-0": [{ name: "iPhone 16", udid: "FIRST", state: "Shutdown" }],
  "com.apple.CoreSimulator.SimRuntime.iOS-26-1": [{ name: "iPad Air", udid: "PAD", state: "Shutdown" }, IPHONE],
};
const BOOT = "xcrun simctl bootstatus NEW -b";
const SHUTDOWN = "xcrun simctl shutdown NEW";

async function freePort() {
  const server = net.createServer().listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address();
  await new Promise((resolve) => server.close(resolve));
  return port;
}

/** A machine with fake tools. `hook` is bash code that each fake runs with its command in $CALL. */
async function machine(t, { devices = DEVICES, tools = ["xcodebuild", "xcrun", "xcodegen"], hook = "" } = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "ios-check-"));
  const bin = path.join(root, "bin");
  const logFile = path.join(root, "log");
  fs.mkdirSync(bin);
  fs.cpSync(import.meta.dirname, path.join(root, "ios/scripts"), { recursive: true });
  // The real generators are not a part of this test.
  fs.rmSync(path.join(root, "ios/scripts/generate.d"), { recursive: true });
  fs.mkdirSync(path.join(root, "ios/scripts/generate.d"));
  fs.writeFileSync(path.join(root, "devices.json"), JSON.stringify({ devices }));
  fs.writeFileSync(logFile, "");
  for (const tool of tools) {
    const body = [
      "#!/bin/bash",
      `CALL="${tool} $*"`,
      `echo "$CALL" >>"${logFile}"`,
      hook,
      `case "$CALL" in *"list devices"*) cat "${root}/devices.json";; esac`,
    ].join("\n");
    fs.writeFileSync(path.join(bin, tool), body, { mode: 0o755 });
  }
  // Only these system tools: a Mac has a real xcodebuild and xcrun in /usr/bin.
  for (const tool of ["bash", "cat", "dirname", "find", "mkdir", "sleep", "sort"]) {
    fs.symlinkSync(["/bin", "/usr/bin"].map((folder) => path.join(folder, tool)).find(fs.existsSync), path.join(bin, tool));
  }
  const env = { ...process.env, PATH: bin, SKYNET_IOS_LOCK_PORT: String(await freePort()) };
  const children = [];
  t.after(() => {
    for (const child of children) child.kill("SIGKILL");
    fs.rmSync(root, { recursive: true, force: true });
  });
  const calls = () => fs.readFileSync(logFile, "utf8").trim().split("\n").filter((line) => !line.includes("version"));
  return {
    root,
    calls,
    start() {
      const child = spawn(process.execPath, [path.join(root, "ios/scripts/check.mjs")], { env });
      children.push(child);
      const result = { child, output: "" };
      child.stdout.on("data", (data) => (result.output += data));
      child.stderr.on("data", (data) => (result.output += data));
      result.done = once(child, "close").then(([code]) => ({ code, output: result.output }));
      return result;
    },
  };
}

async function until(condition) {
  for (let i = 0; i < 200; i++) {
    if (condition()) return;
    await sleep(50);
  }
  assert.fail("timeout");
}

const testing = (call) => call.startsWith("xcodebuild test-without-building");

test("it generates, builds, starts the newest iPhone, tests and shuts it down", async (t) => {
  const mac = await machine(t);
  const { code, output } = await mac.start().done;
  assert.equal(code, 0, output);
  const calls = mac.calls().map((call) => call.replace(/ -project.*id=(\w+).*/, " $1"));
  assert.deepEqual(calls, [
    "xcrun simctl list devices available --json",
    "xcodegen generate",
    "xcodebuild build-for-testing NEW",
    BOOT,
    "xcodebuild test-without-building NEW",
    SHUTDOWN,
  ]);
});

test("only the build trusts the plugin of the pinned terminal package", async (t) => {
  const mac = await machine(t);
  const { code, output } = await mac.start().done;
  assert.equal(code, 0, output);
  const trusting = mac.calls().filter((call) => call.includes("-skipPackagePluginValidation"));
  assert.deepEqual(trusting.map((call) => call.split(" ")[1]), ["build-for-testing"]);
  const project = fs.readFileSync(path.join(import.meta.dirname, "../project.yml"), "utf8");
  assert.match(project, /SwiftTerm:\n +url: \S+\n +exactVersion: \d+\.\d+\.\d+\n/);
});

test("a failed test shuts down the simulator and fails", async (t) => {
  const mac = await machine(t, { hook: 'case "$CALL" in *test-without-building*) exit 65;; esac' });
  const { code, output } = await mac.start().done;
  assert.equal(code, 1);
  assert.match(output, /xcodebuild test-without-building failed \(exit code 65\)/);
  assert.equal(mac.calls().at(-1), SHUTDOWN);
});

test("a failed build starts no simulator", async (t) => {
  const mac = await machine(t, { hook: 'case "$CALL" in *build-for-testing*) exit 65;; esac' });
  assert.equal((await mac.start().done).code, 1);
  assert.ok(!mac.calls().some((call) => call === BOOT || call === SHUTDOWN));
});

test("a failed start of the simulator also shuts it down", async (t) => {
  const mac = await machine(t, { hook: 'case "$CALL" in *bootstatus*) exit 1;; esac' });
  assert.equal((await mac.start().done).code, 1);
  assert.equal(mac.calls().at(-1), SHUTDOWN);
});

test("a simulator that does not shut down is a failure", async (t) => {
  const mac = await machine(t, { hook: 'case "$CALL" in *shutdown*) echo broken >&2; exit 1;; esac' });
  const { code, output } = await mac.start().done;
  assert.equal(code, 1);
  assert.match(output, /cannot shut down iPhone 17 \(NEW\)\nbroken/);
});

test("it does not shut down a simulator that was open before", async (t) => {
  const devices = { "com.apple.CoreSimulator.SimRuntime.iOS-26-1": [{ ...IPHONE, state: "Booted" }] };
  const mac = await machine(t, { devices });
  assert.equal((await mac.start().done).code, 0);
  assert.ok(!mac.calls().some((call) => call === BOOT || call === SHUTDOWN));
});

for (const [signal, expected] of [["SIGINT", 130], ["SIGTERM", 143], ["SIGHUP", 129]]) {
  test(`${signal} stops the tests and shuts down the simulator`, async (t) => {
    const mac = await machine(t, {
      hook: 'case "$CALL" in *test-without-building*) sleep 30 & echo $! >"$(dirname "$0")/pid"; wait;; esac',
    });
    const run = mac.start();
    const pidFile = path.join(mac.root, "bin/pid");
    await until(() => fs.existsSync(pidFile) && fs.readFileSync(pidFile, "utf8").trim());
    run.child.kill(signal);
    const { code, output } = await run.done;
    assert.equal(code, expected, output);
    assert.equal(mac.calls().at(-1), SHUTDOWN);
    const pid = Number(fs.readFileSync(pidFile, "utf8"));
    await until(() => {
      try {
        // A dead process that nobody collected is still in the list of a container.
        return /^State:\s+Z/m.test(fs.readFileSync(`/proc/${pid}/status`, "utf8"));
      } catch {
        try {
          return !process.kill(pid, 0);
        } catch {
          return true;
        }
      }
    });
  });
}

test("a second start waits for the first", async (t) => {
  const mac = await machine(t, {
    hook: 'case "$CALL" in *test-without-building*) while [ ! -e "$(dirname "$0")/go" ]; do sleep 0.05; done;; esac',
  });
  const first = mac.start();
  await until(() => mac.calls().some(testing));
  const second = mac.start();
  await until(() => second.output.includes(`another iOS build runs (process ${first.child.pid})`));
  await sleep(700);
  assert.equal(mac.calls().filter(testing).length, 1);
  fs.writeFileSync(path.join(mac.root, "bin/go"), "");
  assert.equal((await first.done).code, 0);
  assert.equal((await second.done).code, 0);
  const steps = mac.calls().filter((call) => testing(call) || call === SHUTDOWN).map(testing);
  assert.deepEqual(steps, [true, false, true, false]);
});

test("a killed holder leaves no lock", async (t) => {
  const mac = await machine(t, {
    hook: 'case "$CALL" in *build-for-testing*) mkdir "$(dirname "$0")/first" 2>/dev/null && sleep 5;; esac',
  });
  const first = mac.start();
  await until(() => fs.existsSync(path.join(mac.root, "bin/first")));
  const second = mac.start();
  await until(() => second.output.includes("waiting"));
  first.child.kill("SIGKILL");
  assert.equal((await second.done).code, 0);
});

test("a signal also stops a start that waits", async (t) => {
  const mac = await machine(t, { hook: 'case "$CALL" in *build-for-testing*) sleep 3;; esac' });
  mac.start();
  await until(() => mac.calls().some((call) => call.includes("build-for-testing")));
  const second = mac.start();
  await until(() => second.output.includes("waiting"));
  second.child.kill("SIGINT");
  assert.equal((await second.done).code, 130);
});

test("it says when a tool or a simulator runtime is missing", async (t) => {
  const cases = [
    [{ tools: ["xcrun", "xcodegen"] }, /Xcode is missing/],
    [{ hook: 'case "$CALL" in "xcodebuild -version") echo "requires Xcode" >&2; exit 1;; esac' }, /xcode-select -s .*\nrequires Xcode/],
    [{ tools: ["xcrun", "xcodebuild"] }, /XcodeGen is missing.*brew install xcodegen/],
    [{ devices: { "com.apple.CoreSimulator.SimRuntime.iOS-17-5": [IPHONE] } }, /no iPhone simulator with iOS 18.*-downloadPlatform iOS/],
  ];
  for (const [options, message] of cases) {
    const mac = await machine(t, options);
    const { code, output } = await mac.start().done;
    assert.equal(code, 1);
    assert.match(output, message);
    assert.ok(!mac.calls().some((call) => call.includes("build-for-testing")));
  }
});
