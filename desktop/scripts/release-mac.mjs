#!/usr/bin/env node
// Ship a Mac app update (SKY-1303).
//   node scripts/release-mac.mjs <version> [--env production|staging] [--notes "text"]
// Steps: build the app of the environment, sign it with the Developer ID
// from the keychain, notarize it with a notarytool keychain profile, upload
// the zip, and only then write darwin/arm64/latest.json, or
// darwin/arm64/preview/latest.json for a preview version. Installed apps read
// that manifest through the API update feed, so a failed step never points
// them at a missing zip.
//
// Each environment is its own app, so both can be installed side by side:
//   production: "Skynet", com.skynetml.desktop, skynet://, api.skynetml.com
//   staging:    "Skynet Staging", com.skynetml.desktop.staging, skynet-staging://, api-staging.skynetml.com
// The staging app gets the hosted_target.txt stamp, so its backend, its links
// and its update feed all use staging. Each environment has its own bucket
// and its own version line; the version goes only into the built app, never
// into package.json.
//
// Needs:
//   - A "Developer ID Application" certificate in the keychain. With more than
//     one, SKYNET_DEVELOPER_ID names the one to use.
//   - APPLE_KEYCHAIN_PROFILE: a profile from `xcrun notarytool store-credentials`.
//   - SKYNET_SANDBOX_IMAGE_DIR: the job sandbox image (scripts/build-sandbox-image.mjs).
//   - SKYNET_ENGINE_BUILD_T3 and SKYNET_ENGINE_BUILD_NODE: the build of the chat engine (scripts/engine-bundle.mjs).
//   - SKYNET_CURSOR_SDK_LICENCE_ACCEPTED=1: a person accepted the licence of `@cursor/sdk` (local-engine/docs/PACKAGING.md).
//   - The AWS CLI profile `skynet`. DESKTOP_RELEASES_BUCKET overrides the bucket
//     name that the environment Terraform module creates.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { manifestDatabase } from "./release-database.mjs";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const ARCH = "arm64";
const AWS_PROFILE = "skynet";
const STAMP = path.join(desktopDir, "stage", "backend", "core", "hosted_target.txt");
// The productName also names the data folder (~/Library/Application Support/<name>),
// so the two apps never share data. The bundle id keeps their signatures apart:
// Squirrel refuses an update with another bundle id. The URL scheme sends the
// browser's sign-in result to the app that asked for it.
const VARIANTS = {
  production: { productName: "Skynet", appId: "com.skynetml.desktop", scheme: "skynet", stamp: null },
  staging: { productName: "Skynet Staging", appId: "com.skynetml.desktop.staging", scheme: "skynet-staging", stamp: "staging" },
};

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
  if (!opts.version || !/^\d{1,6}\.\d{1,6}\.\d{1,6}(-preview\.\d{8}\.\d{1,6})?$/.test(opts.version)) {
    fail("usage: release-mac.mjs <MAJOR.MINOR.PATCH or MAJOR.MINOR.PATCH-preview.YYYYMMDD.N> [--env production|staging] [--notes text]");
  }
  if (opts.env !== "production" && opts.env !== "staging") fail("--env must be production or staging");
  return opts;
}

function newer(a, b) {
  const pa = a.split(/\.|-preview\./).map(Number);
  const pb = b.split(/\.|-preview\./).map(Number);
  for (let i = 0; i < pa.length; i++) if (pa[i] !== pb[i]) return pa[i] > pb[i];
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
    return JSON.parse(read("aws", ["s3", "cp", `s3://${bucket}/${feedFolder}/latest.json`, "-", "--profile", AWS_PROFILE]));
  } catch (error) {
    // Any other error must stop here: without the live version, an older one could replace it.
    if (/\(404\)|NoSuchKey/.test(String(error.stderr))) return null;
    fail(`cannot read the released version: ${String(error.stderr || error.message).trim()}`);
  }
}

const opts = parseArgs(process.argv.slice(2));
const variant = VARIANTS[opts.env];
// Each channel has its own feed. The app that runs chooses one of them (src/main/updater.ts).
const feedFolder = opts.version.includes("-preview.") ? `darwin/${ARCH}/preview` : `darwin/${ARCH}`;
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
// bundle:stack only warns, so that a development build can do without it.
if (!process.env.SKYNET_ENGINE_BUILD_T3 || !process.env.SKYNET_ENGINE_BUILD_NODE) {
  fail("set SKYNET_ENGINE_BUILD_T3 and SKYNET_ENGINE_BUILD_NODE (scripts/engine-bundle.mjs); a release without them has no chat engine");
}
// The engine contains @cursor/sdk, whose licence reserves all rights. A script must not accept it.
if (process.env.SKYNET_CURSOR_SDK_LICENCE_ACCEPTED !== "1") {
  fail("the chat engine contains @cursor/sdk. After a person accepts its licence, set SKYNET_CURSOR_SDK_LICENCE_ACCEPTED=1 (local-engine/docs/PACKAGING.md)");
}

const bucket = releasesBucket(opts.env);
const live = currentManifest(bucket);
if (live?.version && !newer(opts.version, live.version)) {
  fail(`${opts.version} is not newer than the released ${live.version}`);
}
console.log(`release: ${variant.productName} ${opts.version} for ${opts.env}, signed by team ${teamId}, bucket ${bucket}`);

run("npm", ["run", "build"]);
// Without this, bundle:stack keeps a web app from an older build.
run("npm", ["run", "bundle:stack"], { env: { ...process.env, SKYNET_DESKTOP_REBUILD_FRONTEND: "1" } });
// bundle:stack makes a new stage/ with no stamp. The stamp goes only into the
// staging app, and it leaves stage/ after the build, so a later dev run is not staging.
if (variant.stamp) fs.writeFileSync(STAMP, `${variant.stamp}\n`);
// The variant goes in a config file that extends electron-builder.yml: a -c
// option cannot set a list, and the protocols list must replace the file's
// skynet:// entry, not join it.
const configDir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-release-config-"));
const configPath = path.join(configDir, "electron-builder.json");
fs.writeFileSync(
  configPath,
  JSON.stringify({
    extends: path.join(desktopDir, "electron-builder.yml"),
    appId: variant.appId,
    productName: variant.productName,
    // extraMetadata goes into the app's package.json, where Electron reads its
    // name (the data folder) and version.
    extraMetadata: { productName: variant.productName, version: opts.version },
    // electron-builder notarizes with notarytool through APPLE_KEYCHAIN_PROFILE
    // and staples the app before it makes the zip.
    mac: { identity: identity.replace(/^Developer ID Application: /, ""), notarize: true },
    protocols: [{ name: variant.productName, schemes: [variant.scheme] }],
  }),
);
try {
  run("npx", ["electron-builder", "--mac", "--publish", "never", "--config", configPath]);
} finally {
  fs.rmSync(STAMP, { force: true });
  fs.rmSync(configDir, { recursive: true, force: true });
}

const appPath = path.join(desktopDir, "dist", `mac-${ARCH}`, `${variant.productName}.app`);
const plist = path.join(appPath, "Contents", "Info.plist");
const plistValue = (name) => read("plutil", ["-extract", name, "raw", "-o", "-", plist]).trim();
if (plistValue("CFBundleIdentifier") !== variant.appId) fail(`the built app does not have the bundle id ${variant.appId}`);
if (plistValue("CFBundleShortVersionString") !== opts.version) fail(`the built app does not have the version ${opts.version}`);
const schemes = JSON.parse(read("plutil", ["-extract", "CFBundleURLTypes", "json", "-o", "-", plist])).flatMap((type) => type.CFBundleURLSchemes ?? []);
if (schemes.join(",") !== variant.scheme) fail(`the built app handles ${schemes.join(", ") || "no"} URLs, expected only ${variant.scheme}://`);
const builtStamp = path.join(appPath, "Contents", "Resources", "backend", "core", "hosted_target.txt");
const stampText = fs.existsSync(builtStamp) ? fs.readFileSync(builtStamp, "utf8").trim() : null;
if (stampText !== variant.stamp) fail(`the built app has the stamp ${stampText ?? "none"}, expected ${variant.stamp ?? "none"}`);
run("codesign", ["--verify", "--deep", "--strict", appPath]);
// codesign -dv writes the details to stderr.
const details = read("sh", ["-c", 'codesign -dv "$1" 2>&1', "sh", appPath]);
if (!details.includes(`TeamIdentifier=${teamId}`)) fail(`the built app is not signed by team ${teamId}`);
run("xcrun", ["stapler", "validate", appPath]);

const zipPath = path.join(desktopDir, "dist", `${variant.productName}-${opts.version}-mac-${ARCH}.zip`);
if (!fs.existsSync(zipPath)) fail(`${zipPath} is missing`);
const zip = fs.readFileSync(zipPath);
// No space in the object key.
const key = `darwin/${ARCH}/${variant.productName.replaceAll(" ", "-")}-${opts.version}-mac-${ARCH}.zip`;
const manifest = {
  version: opts.version,
  key,
  notes: opts.notes,
  pub_date: new Date().toISOString(),
  sha512: createHash("sha512").update(zip).digest("base64"),
  database: manifestDatabase(path.join(desktopDir, "stage")),
};

run("aws", ["s3", "cp", zipPath, `s3://${bucket}/${key}`, "--content-type", "application/zip", "--profile", AWS_PROFILE]);
const manifestPath = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "skynet-release-")), "latest.json");
fs.writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`);
run("aws", [
  "s3",
  "cp",
  manifestPath,
  `s3://${bucket}/${feedFolder}/latest.json`,
  "--content-type",
  "application/json",
  "--cache-control",
  "no-cache",
  "--profile",
  AWS_PROFILE,
]);
console.log(`release: ${variant.productName} ${opts.version} is live. Installed apps find it within an hour.`);
