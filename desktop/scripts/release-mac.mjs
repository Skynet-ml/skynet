#!/usr/bin/env node
// Ship a Mac app update (SKY-1303).
//   node scripts/release-mac.mjs <version> [--env production|staging] [--notes "text"]
// Steps: set the version, build and sign with the Developer ID from the
// keychain, notarize with a notarytool keychain profile, upload the zip, and
// only then write darwin/arm64/latest.json. Installed apps read that manifest
// through the API update feed, so a failed step never points them at a
// missing zip.
//
// Needs:
//   - A "Developer ID Application" certificate in the keychain. With more than
//     one, SKYNET_DEVELOPER_ID names the one to use.
//   - APPLE_KEYCHAIN_PROFILE: a profile from `xcrun notarytool store-credentials`.
//   - SKYNET_SANDBOX_IMAGE_DIR: the job sandbox image (scripts/build-sandbox-image.mjs).
//   - The AWS CLI profile `skynet`. DESKTOP_RELEASES_BUCKET overrides the bucket
//     name that the environment Terraform module creates.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const ARCH = "arm64";
const AWS_PROFILE = "skynet";

function fail(message) {
  console.error(`release: ${message}`);
  process.exit(1);
}

function run(cmd, args, opts = {}) {
  execFileSync(cmd, args, { cwd: desktopDir, stdio: "inherit", ...opts });
}

function read(cmd, args) {
  return execFileSync(cmd, args, { cwd: desktopDir, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
}

function parseArgs(argv) {
  const opts = { version: null, env: "production", notes: "" };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--env") opts.env = argv[++i];
    else if (arg === "--notes") opts.notes = argv[++i] ?? "";
    else if (!opts.version) opts.version = arg;
    else fail(`unknown argument ${arg}`);
  }
  if (!opts.version || !/^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(opts.version)) {
    fail("usage: release-mac.mjs <MAJOR.MINOR.PATCH> [--env production|staging] [--notes text]");
  }
  if (opts.env !== "production" && opts.env !== "staging") fail("--env must be production or staging");
  return opts;
}

function newer(a, b) {
  const pa = a.split(".").map(Number);
  const pb = b.split(".").map(Number);
  for (let i = 0; i < 3; i++) if (pa[i] !== pb[i]) return pa[i] > pb[i];
  return false;
}

/** The Developer ID signing identity name. Reads names only, never keys. */
function developerIdentity() {
  const out = read("security", ["find-identity", "-v", "-p", "codesigning"]);
  const names = [...out.matchAll(/"(Developer ID Application: [^"]+ \([A-Z0-9]{10}\))"/g)].map((m) => m[1]);
  if (names.length === 0) {
    fail(
      "no Developer ID Application certificate is in the keychain. Squirrel installs an update only when it has " +
        "the same Developer ID signature, so an ad-hoc build cannot ship. Install the certificate, then run this again.",
    );
  }
  const wanted = process.env.SKYNET_DEVELOPER_ID;
  if (wanted) {
    const match = names.find((name) => name === wanted || name.endsWith(` (${wanted})`));
    if (!match) fail(`SKYNET_DEVELOPER_ID does not match a keychain identity. Found: ${names.join("; ")}`);
    return match;
  }
  if (names.length > 1) fail(`more than one Developer ID; set SKYNET_DEVELOPER_ID to one of: ${names.join("; ")}`);
  return names[0];
}

function releasesBucket(env) {
  if (process.env.DESKTOP_RELEASES_BUCKET) return process.env.DESKTOP_RELEASES_BUCKET;
  const account = read("aws", ["sts", "get-caller-identity", "--query", "Account", "--output", "text", "--profile", AWS_PROFILE]).trim();
  return `skynet-${env}-desktop-releases-${account}`;
}

function currentManifest(bucket) {
  try {
    return JSON.parse(read("aws", ["s3", "cp", `s3://${bucket}/darwin/${ARCH}/latest.json`, "-", "--profile", AWS_PROFILE]));
  } catch {
    return null;
  }
}

const opts = parseArgs(process.argv.slice(2));
if (process.platform !== "darwin") fail("run this on a Mac");

const identity = developerIdentity();
const teamId = /\(([A-Z0-9]{10})\)$/.exec(identity)[1];
if (!process.env.APPLE_KEYCHAIN_PROFILE) {
  fail("set APPLE_KEYCHAIN_PROFILE to a notarytool keychain profile (xcrun notarytool store-credentials <name>)");
}
const imageDir = process.env.SKYNET_SANDBOX_IMAGE_DIR;
if (!imageDir || !fs.existsSync(path.join(imageDir, "image.tar"))) {
  fail("set SKYNET_SANDBOX_IMAGE_DIR to a folder from scripts/build-sandbox-image.mjs; a build without it cannot run jobs");
}

const bucket = releasesBucket(opts.env);
const live = currentManifest(bucket);
if (live?.version && !newer(opts.version, live.version)) {
  fail(`${opts.version} is not newer than the released ${live.version}`);
}
console.log(`release: ${opts.version} for ${opts.env}, signed by team ${teamId}, bucket ${bucket}`);

run("npm", ["version", opts.version, "--no-git-tag-version", "--allow-same-version"]);
run("npm", ["run", "build"]);
run("npm", ["run", "bundle:stack"]);
// electron-builder notarizes with notarytool through APPLE_KEYCHAIN_PROFILE and
// staples the app before it makes the zip.
run("npx", [
  "electron-builder",
  "--mac",
  "--publish",
  "never",
  `-c.mac.identity=${identity.replace(/^Developer ID Application: /, "")}`,
  "-c.mac.notarize=true",
]);

const appPath = path.join(desktopDir, "dist", `mac-${ARCH}`, "Skynet.app");
run("codesign", ["--verify", "--deep", "--strict", appPath]);
// codesign -dv writes the details to stderr.
const details = read("sh", ["-c", 'codesign -dv "$1" 2>&1', "sh", appPath]);
if (!details.includes(`TeamIdentifier=${teamId}`)) fail(`the built app is not signed by team ${teamId}`);
run("xcrun", ["stapler", "validate", appPath]);

const zipName = `Skynet-${opts.version}-${ARCH}.zip`;
const zipPath = path.join(desktopDir, "dist", zipName);
if (!fs.existsSync(zipPath)) fail(`${zipPath} is missing`);
const zip = fs.readFileSync(zipPath);
const key = `darwin/${ARCH}/${zipName}`;
const manifest = {
  version: opts.version,
  key,
  notes: opts.notes,
  pub_date: new Date().toISOString(),
  sha512: createHash("sha512").update(zip).digest("base64"),
};

run("aws", ["s3", "cp", zipPath, `s3://${bucket}/${key}`, "--content-type", "application/zip", "--profile", AWS_PROFILE]);
const manifestPath = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "skynet-release-")), "latest.json");
fs.writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`);
run("aws", [
  "s3",
  "cp",
  manifestPath,
  `s3://${bucket}/darwin/${ARCH}/latest.json`,
  "--content-type",
  "application/json",
  "--cache-control",
  "no-cache",
  "--profile",
  AWS_PROFILE,
]);
console.log(`release: ${opts.version} is live. Installed apps find it within an hour. Commit the version bump in desktop/package.json.`);
