import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { checkCheckout, commitDate, copyPackage, cratesOf, isOpenLicence, MONITORS, machOFiles, packageTree, readPin, useEngineBundle, useWslEngine, writeLicences } from "../scripts/engine-bundle.mjs";

let root: string;
beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-bundle-"));
});
afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

const git = (...args: string[]) =>
  execFileSync("git", ["-C", root, "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", ...args], { encoding: "utf8" }).trim();

describe("checkCheckout", () => {
  it("accepts only an unchanged checkout at the pinned commit", () => {
    git("init", "-q");
    fs.writeFileSync(path.join(root, "file"), "one");
    git("add", ".");
    git("commit", "-qm", "one");
    const head = git("rev-parse", "HEAD");
    expect(() => checkCheckout(root, head)).not.toThrow();
    expect(() => checkCheckout(root, readPin().t3Commit)).toThrow(/checkout is at/);
    fs.writeFileSync(path.join(root, "file"), "two");
    expect(() => checkCheckout(root, head)).toThrow(/local changes/);
  });

  it("refuses a folder that is not the top of a checkout", () => {
    expect(() => checkCheckout(root, readPin().t3Commit)).toThrow(/not the top folder/);
  });
});

it("gives the commit's time in UTC, so that texts sort by time", () => {
  git("init", "-q");
  execFileSync("git", ["-C", root, "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", "commit", "-qm", "one", "--allow-empty"], {
    env: { ...process.env, GIT_COMMITTER_DATE: "2026-01-01T23:30:00-08:00" },
  });
  expect(commitDate(root)).toBe("2026-01-02T07:30:00.000Z");
});

describe("machOFiles", () => {
  it("finds native Mac files by their content", () => {
    fs.mkdirSync(path.join(root, "a"));
    fs.writeFileSync(path.join(root, "a/lib.node"), Buffer.from([0xcf, 0xfa, 0xed, 0xfe, 0]));
    fs.writeFileSync(path.join(root, "a/lib.js"), "text");
    fs.writeFileSync(path.join(root, "empty"), "");
    expect(machOFiles(root)).toEqual(["a/lib.node"]);
  });
});

it("lists the crates of the resource monitor, without T3's own", () => {
  const source = "registry+https://example.com/index";
  expect(
    cratesOf({
      packages: [
        { name: "t3-resource-monitor", version: "0.1.0", license: "MIT", manifest_path: "/t3/Cargo.toml", source: null },
        { name: "serde", version: "1.0.228", license: "MIT OR Apache-2.0", manifest_path: "/crates/serde/Cargo.toml", source },
      ],
    }),
  ).toEqual([{ name: "serde", version: "1.0.228", license: "MIT OR Apache-2.0", dir: "/crates/serde" }]);
});

it("lists a package of the app with all that it needs, each one time", () => {
  const add = (dir: string, dependencies: Record<string, string>) => {
    fs.mkdirSync(path.join(root, dir), { recursive: true });
    fs.writeFileSync(path.join(root, dir, "package.json"), JSON.stringify({ dependencies }));
  };
  add("node_modules/bus", { xml: "1", long: "1" });
  add("node_modules/bus/node_modules/long", {});
  add("node_modules/long", {});
  add("node_modules/xml", { bus: "1" });
  const top = fs.realpathSync(root);
  expect([...packageTree(root, "bus")].map((dir) => path.relative(top, dir))).toEqual(["node_modules/bus", "node_modules/xml", "node_modules/bus/node_modules/long"]);
});

it("knows an open licence also when a crate gives a choice", () => {
  for (const open of ["MIT", "MIT OR Apache-2.0", "MIT/Apache-2.0", "Unlicense OR MIT"]) expect(isOpenLicence(open), open).toBe(true);
  for (const closed of [null, undefined, "GPL-3.0", "SEE LICENSE IN README.md", "MIT AND GPL-3.0"]) expect(isOpenLicence(closed), String(closed)).toBe(false);
});

it("puts the resource monitor where T3's server looks, on each system", () => {
  // T3's apps/server/src/resourceTelemetry/ResourceMonitorBinary.ts: <platform>-<arch>/<name>, and ".exe" on Windows.
  expect(Object.fromEntries(Object.entries(MONITORS).map(([target, { file }]) => [target, file]))).toEqual({
    darwin: "darwin-arm64/t3-resource-monitor",
    win32: "win32-x64/t3-resource-monitor.exe",
    linux: "linux-x64/t3-resource-monitor",
  });
});

describe("copyPackage", () => {
  const copied = (name: string, target: "darwin" | "win32" | "linux", files: string[]) => {
    for (const file of files) {
      fs.mkdirSync(path.dirname(path.join(root, "from", file)), { recursive: true });
      fs.writeFileSync(path.join(root, "from", file), "");
    }
    copyPackage(name, path.join(root, "from"), path.join(root, "to"), target);
    return files.filter((file) => fs.existsSync(path.join(root, "to", file)));
  };
  const onnx = ["darwin/arm64/libonnxruntime.1.dylib", "darwin/arm64/libonnxruntime.1.31.1.dylib", "darwin/arm64/onnxruntime_binding.node", "linux/x64/onnxruntime_binding.node", "win32/arm64/onnxruntime_binding.node", "win32/x64/onnxruntime_binding.node"].map((file) => `bin/napi-v6/${file}`);

  it("keeps the ONNX files of one system, and one copy of the Mac library", () => {
    expect(copied("onnxruntime-node", "darwin", ["dist/index.js", "script/install.js", ...onnx])).toEqual(["dist/index.js", onnx[0], onnx[2]]);
  });

  it("keeps the ONNX files of Windows x64", () => {
    expect(copied("onnxruntime-node", "win32", onnx)).toEqual([onnx[5]]);
  });

  it("keeps the ONNX files of Linux x64", () => {
    expect(copied("onnxruntime-node", "linux", onnx)).toEqual([onnx[3]]);
  });

  it("keeps the scripts of koffi that are between its sources", () => {
    const kept = ["index.cjs", "src/koffi/index.cjs", "src/koffi/src/static.cjs"];
    expect(copied("koffi", "darwin", [...kept, "src/koffi/src/ffi.cc", "src/koffi/src/abi/arm64_asm.S", "vendor/node-api-headers/a.h", "doc/index.md"])).toEqual(kept);
  });

  it("keeps the one file and the rules that read mathematics aloud", () => {
    const kept = ["LICENSE", "lib/sre.js", "lib/mathmaps/en.json"];
    expect(copied("speech-rule-engine", "darwin", [...kept, "js/index.js", "mjs/index.js", "bin/sre"])).toEqual(kept);
  });

  it("keeps what drives the browser of the server, with its licences, and no script that installs a browser", () => {
    const kept = ["LICENSE", "NOTICE", "ThirdPartyNotices.txt", "index.js", "browsers.json", "lib/coreBundle.js", "lib/utilsBundle.js", "lib/utilsBundle.js.LICENSE"];
    const dropped = ["cli.js", "bin/install_media_pack.ps1", "lib/entry/mcp.js", "lib/tools/cli-client/cli.js", "lib/vite/traceViewer/index.html", "types/types.d.ts"];
    expect(copied("playwright-core", "darwin", [...kept, ...dropped])).toEqual(kept);
  });

  it("keeps the build of the Cursor SDK that require() loads", () => {
    expect(copied("@cursor/sdk", "darwin", ["LICENSE.md", "dist/cjs/index.js", "dist/cjs/index.d.ts", "dist/esm/index.js", "dist/bundled/index.js"])).toEqual(["LICENSE.md", "dist/cjs/index.js"]);
  });
});

it("pins the Mac files and a full commit", () => {
  expect(readPin().machO).toHaveLength(18);
  expect(readPin().t3Commit).toMatch(/^[0-9a-f]{40}$/);
});

it("pins the Node archive of each system", () => {
  expect(Object.keys(readPin().nodeSha256)).toEqual(["darwin-arm64", "linux-x64", "win-x64"]);
  for (const sha of Object.values(readPin().nodeSha256)) expect(sha).toMatch(/^[0-9a-f]{64}$/);
});

it("takes a finished bundle only when it has the pinned versions and the right system", () => {
  const from = path.join(root, "made");
  const out = path.join(root, "stage");
  fs.mkdirSync(from);
  fs.mkdirSync(out);
  fs.writeFileSync(path.join(out, "old"), "");
  const { t3Commit, nodeVersion } = readPin();
  const made = { t3Commit, nodeVersion, target: "darwin" };
  for (const wrong of [{ t3Commit: "0" }, { nodeVersion: "1.0.0" }, { target: "linux" }]) {
    fs.writeFileSync(path.join(from, "engine.json"), JSON.stringify({ ...made, ...wrong }));
    expect(() => useEngineBundle(from, out, "darwin")).toThrow(Object.keys(wrong)[0]);
  }
  expect(fs.readdirSync(out)).toEqual(["old"]);
  fs.writeFileSync(path.join(from, "engine.json"), JSON.stringify(made));
  useEngineBundle(from, out, "darwin");
  expect(fs.readdirSync(out)).toEqual(["engine.json"]);
});

it("puts only an unchanged Linux engine with the pinned versions in the Windows app", () => {
  const from = path.join(root, "made");
  const out = path.join(root, "stage", "wsl");
  fs.mkdirSync(from);
  const { t3Commit, nodeVersion } = readPin();
  const made = (target: string) => fs.writeFileSync(path.join(from, "engine.json"), JSON.stringify({ t3Commit, nodeVersion, target }));
  fs.writeFileSync(path.join(from, "wsl-runtime.tar.gz"), "archive");
  fs.writeFileSync(path.join(from, "wsl-runtime.tar.gz.sha256"), `${createHash("sha256").update("archive").digest("hex")}\n`);
  made("win32");
  expect(() => useWslEngine(from, out)).toThrow("target");
  made("linux");
  useWslEngine(from, out);
  expect(fs.readdirSync(out)).toEqual(["wsl-runtime.tar.gz", "wsl-runtime.tar.gz.sha256"]);
  fs.rmSync(out, { recursive: true });
  fs.writeFileSync(path.join(from, "wsl-runtime.tar.gz"), "changed");
  expect(() => useWslEngine(from, out)).toThrow("wrong checksum");
  expect(fs.existsSync(out)).toBe(false);
});

it("writes the licence file that the backend reads, and lists what a person must settle", () => {
  const folder = (name: string, files: Record<string, string>) => {
    const dir = path.join(root, name);
    fs.mkdirSync(dir);
    for (const [file, text] of Object.entries(files)) fs.writeFileSync(path.join(dir, file), text);
    return dir;
  };
  const t3 = folder("t3", { LICENSE: "T3 text\n" });
  const node = folder("node", { LICENSE: "Node text\n" });
  const first = folder("first", {
    "package.json": JSON.stringify({ name: "@a/b", version: "1.2.3", license: "MIT" }),
    LICENSE: `First\n\n${"-".repeat(72)}\n\nsecond part\n`,
  });
  const crate = folder("crate", {});
  const out = folder("out", {});
  const open = writeLicences(out, t3, node, new Set([first]), [{ name: "c", version: "2.0.0", license: null, dir: crate }]);
  // The backend's test_licences.py reads the same file, so the two sides keep one format.
  const shared = new URL("../../backend/core/local/t3/tests/fixtures/licence-packages.txt", import.meta.url);
  expect(fs.readFileSync(path.join(out, "licenses", "packages.txt"), "utf8")).toBe(fs.readFileSync(shared, "utf8"));
  expect(fs.readFileSync(path.join(out, "licenses", "T3-LICENSE.txt"), "utf8")).toBe("T3 text\n");
  expect(fs.readFileSync(path.join(out, "licenses", "node-LICENSE.txt"), "utf8")).toBe("Node text\n");
  expect(open).toHaveLength(3);
});
