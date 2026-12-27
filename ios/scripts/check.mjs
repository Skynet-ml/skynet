#!/usr/bin/env node
// The Mac gate of the iPhone app (just ios-check): generate, build, unit tests and
// the smoke test on a simulator. It shuts down the simulator that it started, also
// after a failure or a signal.
import { spawn, spawnSync } from "node:child_process";
import os from "node:os";
import path from "node:path";
import { machineLock } from "./lock.mjs";

const iosDir = path.resolve(import.meta.dirname, "..");
const SCHEME = "Skynet-Staging";
const MIN_IOS = 18;
const KILL_AFTER_MS = 10_000;

const log = (message) => console.log(`ios-check: ${message}`);
const stop = new AbortController();
let child = null;

/** Runs a command. It has its own process group, so a signal reaches it only through this script. */
function run(command, args) {
  stop.signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    child = spawn(command, args, { cwd: iosDir, stdio: ["ignore", "inherit", "inherit"], detached: true });
    child.once("error", reject);
    child.once("close", (code, signal) => {
      child = null;
      if (stop.signal.aborted) reject(stop.signal.reason);
      else if (code === 0) resolve();
      else reject(new Error(`${command} ${args[0]} failed (${signal ?? `exit code ${code}`})`));
    });
  });
}

function killChild(signal) {
  try {
    if (child) process.kill(-child.pid, signal);
  } catch {
    // The process group ended before the signal.
  }
}

for (const name of ["SIGINT", "SIGTERM", "SIGHUP"]) {
  process.on(name, () => {
    if (stop.signal.aborted) return;
    stop.abort(Object.assign(new Error(`stopped by ${name}`), { exitCode: 128 + os.constants.signals[name] }));
    killChild("SIGTERM");
    setTimeout(() => killChild("SIGKILL"), KILL_AFTER_MS).unref();
  });
}

function read(command, args) {
  return spawnSync(command, args, { cwd: iosDir, encoding: "utf8" });
}

function checkTools() {
  const xcode = read("xcodebuild", ["-version"]);
  if (xcode.status !== 0) {
    throw new Error(
      "Xcode is missing or not selected. Install it from the App Store, then run: " +
        `sudo xcode-select -s /Applications/Xcode.app\n${xcode.stderr ?? ""}`.trim(),
    );
  }
  if (read("xcodegen", ["--version"]).error) throw new Error("XcodeGen is missing. Run: brew install xcodegen");
}

/** The newest iPhone simulator. One that is not open comes first, so an open simulator of the user stays free. */
function pickSimulator() {
  const list = read("xcrun", ["simctl", "list", "devices", "available", "--json"]);
  if (list.status !== 0) throw new Error(`simctl cannot list the simulators\n${list.stderr ?? ""}`.trim());
  const phones = Object.entries(JSON.parse(list.stdout).devices).flatMap(([runtime, devices]) => {
    const [, major, minor] = /\.iOS-(\d+)-(\d+)/.exec(runtime) ?? [];
    if (!(Number(major) >= MIN_IOS)) return [];
    return devices
      .filter((device) => device.name.startsWith("iPhone"))
      .map((device) => ({ ...device, version: Number(major) * 100 + Number(minor), open: device.state !== "Shutdown" }));
  });
  if (phones.length === 0) {
    throw new Error(
      `no iPhone simulator with iOS ${MIN_IOS} or newer. Install a runtime: xcodebuild -downloadPlatform iOS. ` +
        "Then add an iPhone in Xcode: Window > Devices and Simulators.",
    );
  }
  return phones.sort((a, b) => a.open - b.open || b.version - a.version)[0];
}

function shutDown(simulator) {
  // A new process group: a second Ctrl-C must not stop the shutdown.
  const result = spawnSync("xcrun", ["simctl", "shutdown", simulator.udid], { encoding: "utf8", detached: true });
  if (result.status === 0) log(`shut down ${simulator.name}`);
  else if (!/current state: Shutdown/.test(result.stderr ?? "")) {
    throw new Error(`cannot shut down ${simulator.name} (${simulator.udid})\n${result.stderr ?? ""}`.trim());
  }
}

async function main() {
  checkTools();
  const free = await machineLock(log, stop.signal);
  let started = null;
  try {
    const simulator = pickSimulator();
    const xcodebuild = (action, ...flags) =>
      run("xcodebuild", [
        action,
        ...["-project", "Skynet.xcodeproj", "-scheme", SCHEME],
        ...["-destination", `platform=iOS Simulator,id=${simulator.udid}`],
        // Parallel tests start copies of the simulator, and nothing here would shut them down.
        ...["-parallel-testing-enabled", "NO"],
        ...flags,
      ]);
    await run("bash", ["scripts/generate.sh"]);
    // SwiftTerm builds with a package plugin, and xcodebuild cannot ask a person to trust it.
    // project.yml pins SwiftTerm to an exact version, so no new plugin code comes in unseen.
    // SwiftTerm also has a Metal shader. From Xcode 26 on, the compiler for it is a separate download:
    // xcodebuild -downloadComponent MetalToolchain
    await xcodebuild("build-for-testing", "-skipPackagePluginValidation");
    log(`tests on ${simulator.name}, ${simulator.udid}`);
    if (!simulator.open) {
      stop.signal.throwIfAborted();
      started = simulator;
      await run("xcrun", ["simctl", "bootstatus", simulator.udid, "-b"]);
    }
    await xcodebuild("test-without-building");
  } finally {
    try {
      if (started) shutDown(started);
    } finally {
      await free();
    }
  }
  log("passed");
}

try {
  await main();
} catch (caught) {
  const error = stop.signal.aborted ? stop.signal.reason : caught;
  console.error(`ios-check: ${error.message}`);
  process.exitCode = error.exitCode ?? 1;
}
