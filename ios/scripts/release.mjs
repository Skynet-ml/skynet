#!/usr/bin/env node
// Send an iPhone build to TestFlight (SKY-1722).
//   node ios/scripts/release.mjs <version> [--env production|staging] [--dry-run]
// Steps: archive, export, check the exported app, upload its symbols to Sentry, and
// only then upload the app. --dry-run stops before the two uploads.
//
// The build number is the UTC time. The last released version comes from App Store
// Connect, because only it knows what the testers have. A version must be newer,
// also for a new build of the same code, as in desktop/scripts/release-mac.mjs.
//
// Needs, from the environment:
//   - APP_STORE_CONNECT_KEY_PATH: the key file AuthKey_<key id>.p8, outside the repository.
//     Its role must allow cloud signing, so this Mac needs no certificate.
//   - APP_STORE_CONNECT_ISSUER_ID
//   - APPLE_TEAM_ID
//   - SENTRY_DSN: optional. Without it the app sends no crash reports. With it the
//     release also needs sentry-cli, SENTRY_ORG, SENTRY_PROJECT and SENTRY_AUTH_TOKEN.
import { spawn } from "node:child_process";
import { createPrivateKey, sign } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import { machineLock } from "./lock.mjs";

const iosDir = path.resolve(import.meta.dirname, "..");
const API = "https://api.appstoreconnect.apple.com";
const VARIANTS = {
  production: {
    scheme: "Skynet",
    bundleId: "com.skynetml.ios",
    urlScheme: "skynet-ios",
    apiHost: "api.skynetml.com",
  },
  staging: {
    scheme: "Skynet-Staging",
    bundleId: "com.skynetml.ios.staging",
    urlScheme: "skynet-ios-staging",
    apiHost: "api-staging.skynetml.com",
  },
};

// Each value here becomes [secret] in all output, also in the output of the tools.
const secrets = new Set();
// The tools do not inherit these variables: only the tool that needs a value gets it.
const settings = {};
const childEnv = { ...process.env };
for (const name of [
  "APP_STORE_CONNECT_KEY_PATH",
  "APP_STORE_CONNECT_ISSUER_ID",
  "SENTRY_DSN",
  "SENTRY_AUTH_TOKEN",
]) {
  settings[name] = process.env[name]?.trim() ?? "";
  delete childEnv[name];
}
hide(settings.APP_STORE_CONNECT_ISSUER_ID);
hide(settings.SENTRY_DSN);
hide(settings.SENTRY_AUTH_TOKEN);

function hide(value) {
  // A shorter text is not a secret, and it would hide normal words.
  if (value && value.length >= 6) secrets.add(value);
}

function redact(text) {
  // The longest first: one secret can be a part of another.
  return [...secrets]
    .sort((a, b) => b.length - a.length)
    .reduce((result, secret) => result.replaceAll(secret, "[secret]"), text);
}

const log = (message) => console.log(redact(`release: ${message}`));

function fail(message) {
  throw new Error(message);
}

/** Runs a tool and returns its output. All output is redacted before it is printed. */
async function run(command, args, { quiet = false, env = childEnv } = {}) {
  const child = spawn(command, args, { cwd: iosDir, env, stdio: ["ignore", "pipe", "pipe"] });
  const lines = { stdout: [], stderr: [] };
  const code = await new Promise((resolve, reject) => {
    child.once("error", (error) => reject(error.code === "ENOENT" ? new Error(`${command} is missing`) : error));
    for (const name of ["stdout", "stderr"]) {
      createInterface({ input: child[name], crlfDelay: Infinity }).on("line", (line) => {
        lines[name].push(line);
        if (!quiet) console.log(redact(line));
      });
    }
    child.once("close", resolve);
  });
  if (code !== 0) fail([`${command} ${args[0]} failed (exit code ${code})`, ...(quiet ? lines.stderr : [])].join("\n"));
  return { stdout: lines.stdout.join("\n"), all: [...lines.stdout, ...lines.stderr].join("\n") };
}

function parseArgs(argv) {
  const usage = "usage: release.mjs <MAJOR.MINOR.PATCH> [--env production|staging] [--dry-run]";
  const opts = { version: null, env: "production", dryRun: false };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--env") opts.env = argv[++i];
    else if (arg === "--dry-run") opts.dryRun = true;
    else if (opts.version === null && !arg.startsWith("-")) opts.version = arg;
    else fail(`unknown argument ${arg}\n${usage}`);
  }
  if (!/^(0|[1-9]\d{0,5})(\.(0|[1-9]\d{0,5})){2}$/.test(opts.version ?? "")) fail(usage);
  if (!Object.hasOwn(VARIANTS, opts.env ?? "")) fail(`--env must be production or staging\n${usage}`);
  return opts;
}

function newer(a, b) {
  const [pa, pb] = [a, b].map((version) => version.split(".").map(Number));
  for (let i = 0; i < 3; i++) if (pa[i] !== (pb[i] ?? 0)) return pa[i] > (pb[i] ?? 0);
  return false;
}

function required(name) {
  return (settings[name] ?? process.env[name]?.trim()) || fail(`set ${name}`);
}

function readKey() {
  const given = required("APP_STORE_CONNECT_KEY_PATH");
  const issuer = required("APP_STORE_CONNECT_ISSUER_ID");
  if (!fs.existsSync(given)) fail("APP_STORE_CONNECT_KEY_PATH names no file");
  const file = fs.realpathSync(given);
  const root = fs.realpathSync(path.resolve(iosDir, ".."));
  if (!path.relative(root, file).startsWith(`..${path.sep}`)) {
    fail("the App Store Connect key is in the repository. Move it to a folder outside the repository");
  }
  const id = /^AuthKey_([A-Z0-9]+)\.p8$/.exec(path.basename(file))?.[1];
  if (!id) fail("the name of the key file must be AuthKey_<key id>.p8, as App Store Connect gives it");
  hide(id);
  const pem = fs.readFileSync(file, "utf8");
  const body = pem.split(/\r?\n/).filter((line) => line && !line.startsWith("-----"));
  for (const text of [pem.trim(), body.join(""), ...body]) hide(text);
  let key;
  try {
    key = createPrivateKey(pem);
  } catch {
    fail("the App Store Connect key file holds no private key");
  }
  if (key.asymmetricKeyType !== "ec") fail("the App Store Connect key has the wrong type");
  return { file, id, issuer, key };
}

function token({ id, issuer, key }) {
  const encode = (value) => Buffer.from(JSON.stringify(value)).toString("base64url");
  const now = Math.floor(Date.now() / 1000);
  const text = `${encode({ alg: "ES256", kid: id, typ: "JWT" })}.${encode({
    iss: issuer,
    iat: now,
    exp: now + 300,
    aud: "appstoreconnect-v1",
  })}`;
  const signature = sign("sha256", Buffer.from(text), { key, dsaEncoding: "ieee-p1363" }).toString("base64url");
  hide(signature);
  return `${text}.${signature}`;
}

/** The Apple ID of the app and its newest version in App Store Connect; `last` is null when it has no build. */
async function appRecord(key, bundleId) {
  const authorization = `Bearer ${token(key)}`;
  const get = async (url) => {
    // The token goes only to Apple, also when an answer names the next page.
    if (new URL(url).origin !== API) fail("App Store Connect named a page on another host");
    const response = await fetch(url, { headers: { authorization } });
    if (!response.ok) fail(`App Store Connect answered ${response.status}, so the last version is unknown`);
    return response.json();
  };
  const apps = await get(`${API}/v1/apps?${new URLSearchParams({ "filter[bundleId]": bundleId })}`);
  const app = apps.data.find((item) => item.attributes.bundleId === bundleId);
  if (!app) fail(`App Store Connect has no app ${bundleId}. Create it there first`);
  let last = null;
  const query = new URLSearchParams({ "filter[app]": app.id, "filter[platform]": "IOS", limit: "200" });
  for (let url = `${API}/v1/preReleaseVersions?${query}`; url; ) {
    const page = await get(url);
    for (const { attributes } of page.data) {
      if (last === null || newer(attributes.version, last)) last = attributes.version;
    }
    url = page.links?.next;
  }
  return { appleId: app.id, last };
}

async function sentrySettings() {
  const { SENTRY_DSN: dsn, SENTRY_AUTH_TOKEN: authToken } = settings;
  if (!dsn) return null;
  if (!URL.canParse(dsn) || new URL(dsn).protocol !== "https:") fail("SENTRY_DSN is not an https address");
  hide(new URL(dsn).username);
  if (!authToken) fail("set SENTRY_AUTH_TOKEN: without the symbols nobody can read a crash report");
  const env = {
    ...childEnv,
    SENTRY_AUTH_TOKEN: authToken,
    SENTRY_ORG: required("SENTRY_ORG"),
    SENTRY_PROJECT: required("SENTRY_PROJECT"),
  };
  await run("sentry-cli", ["--version"], { quiet: true });
  return { dsn, env };
}

async function readPlist(file) {
  return JSON.parse((await run("plutil", ["-convert", "json", "-o", "-", file], { quiet: true })).stdout);
}

/** Checks the app that goes to Apple. Each problem stops the release. */
async function checkApp(app, expected) {
  const info = await readPlist(path.join(app, "Info.plist"));
  for (const [key, value] of Object.entries(expected)) {
    if (info[key] !== value) fail(`the built app has ${key} ${JSON.stringify(info[key])}, expected ${JSON.stringify(value)}`);
  }
  const schemes = (info.CFBundleURLTypes ?? []).flatMap((type) => type.CFBundleURLSchemes ?? []);
  if (schemes.join() !== expected.SkynetURLScheme) fail(`the built app opens the URL schemes ${schemes.join()}`);
  if (typeof info.ITSAppUsesNonExemptEncryption !== "boolean") {
    fail("the built app has no encryption answer (ITSAppUsesNonExemptEncryption in ios/project.yml)");
  }
  const manifest = path.join(app, "PrivacyInfo.xcprivacy");
  if (!fs.existsSync(manifest)) fail("the built app has no privacy manifest (PrivacyInfo.xcprivacy)");
  if (!(await readPlist(manifest)).NSPrivacyAccessedAPITypes?.length) {
    fail("the privacy manifest of the built app has no API reasons");
  }
  await run("codesign", ["--verify", "--deep", "--strict", app], { quiet: true });
}

function exportOptions(teamId) {
  return `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>method</key><string>app-store-connect</string>
	<key>destination</key><string>export</string>
	<key>signingStyle</key><string>automatic</string>
	<key>teamID</key><string>${teamId}</string>
	<key>uploadSymbols</key><true/>
	<key>manageAppVersionAndBuildNumber</key><false/>
</dict>
</plist>
`;
}

/** The only entry of a folder with this extension. */
function only(folder, extension) {
  const names = fs.existsSync(folder) ? fs.readdirSync(folder).filter((name) => name.endsWith(extension)) : [];
  if (names.length !== 1) fail(`expected one ${extension} in ${folder}, found ${names.length}`);
  return path.join(folder, names[0]);
}

async function build({ version, variant, key, teamId, sentry }) {
  const number = new Date().toISOString().replace(/\D/g, "").slice(0, 12);
  const out = path.join(iosDir, "DerivedData", "release", `${variant.bundleId}-${version}-${number}`);
  const archive = path.join(out, "Skynet.xcarchive");
  const options = path.join(out, "ExportOptions.plist");
  const auth = [
    "-allowProvisioningUpdates",
    ...["-authenticationKeyPath", key.file, "-authenticationKeyID", key.id, "-authenticationKeyIssuerID", key.issuer],
  ];
  fs.mkdirSync(out, { recursive: true });
  fs.writeFileSync(options, exportOptions(teamId));
  log(`${variant.bundleId} ${version}, build ${number}`);
  await run("bash", ["scripts/generate.sh"]);
  await run("xcodebuild", [
    "archive",
    ...["-project", "Skynet.xcodeproj", "-scheme", variant.scheme],
    ...["-destination", "generic/platform=iOS", "-archivePath", archive],
    // The plugin of SwiftTerm: see check.mjs.
    "-skipPackagePluginValidation",
    ...auth,
    `MARKETING_VERSION=${version}`,
    `CURRENT_PROJECT_VERSION=${number}`,
    `DEVELOPMENT_TEAM=${teamId}`,
    `APP_SENTRY_DSN=${sentry?.dsn ?? ""}`,
  ]);
  await run("xcodebuild", [
    "-exportArchive",
    ...["-archivePath", archive, "-exportPath", path.join(out, "export"), "-exportOptionsPlist", options],
    ...auth,
  ]);
  const ipa = only(path.join(out, "export"), ".ipa");
  await run("unzip", ["-q", ipa, "-d", path.join(out, "app")]);
  await checkApp(only(path.join(out, "app", "Payload"), ".app"), {
    CFBundleIdentifier: variant.bundleId,
    CFBundleShortVersionString: version,
    CFBundleVersion: number,
    SkynetAPIHost: variant.apiHost,
    SkynetURLScheme: variant.urlScheme,
    SkynetSentryDSN: sentry?.dsn ?? "",
  });
  log(`checked ${ipa}`);
  return { archive, ipa, number };
}

async function upload(ipa, key, { appleId, bundleId, version, number }) {
  const { all } = await run(
    "xcrun",
    [
      ...["altool", "--upload-package", ipa, "--type", "ios"],
      // Without the Apple ID, altool of Xcode 26 can pick another app whose bundle id starts with the same text.
      ...["--apple-id", appleId, "--bundle-id", bundleId],
      ...["--bundle-version", number, "--bundle-short-version-string", version],
      ...["--api-key", key.id, "--api-issuer", key.issuer],
    ],
    // altool finds the key file by its name in this folder.
    { env: { ...childEnv, API_PRIVATE_KEYS_DIR: path.dirname(key.file) } },
  );
  // Some versions of altool report a failed upload with exit code 0.
  if (/\*\*\* Error|UPLOAD FAILED/i.test(all)) fail("altool could not upload the app");
}

async function release(argv) {
  const opts = parseArgs(argv);
  const variant = VARIANTS[opts.env];
  const teamId = required("APPLE_TEAM_ID");
  if (!/^[A-Z0-9]{10}$/.test(teamId)) fail("APPLE_TEAM_ID must have 10 capital letters and digits");
  // The key comes before the first tool, so no tool can print a value that is not yet hidden.
  const key = readKey();
  const sentry = await sentrySettings();
  if (!sentry) log("SENTRY_DSN is not set: this build sends no crash reports");
  const status = await run("git", ["status", "--porcelain"], { quiet: true });
  if (status.stdout) fail(`the worktree is not clean:\n${status.stdout}`);
  await run("xcodebuild", ["-version"], { quiet: true });

  const free = await machineLock(log);
  try {
    const { appleId, last } = await appRecord(key, variant.bundleId);
    if (last && !newer(opts.version, last)) fail(`${opts.version} is not newer than the released ${last}`);
    const { archive, ipa, number } = await build({ version: opts.version, variant, key, teamId, sentry });
    if (opts.dryRun) return log("dry run: nothing was uploaded");
    if (sentry) {
      await run("sentry-cli", ["debug-files", "upload", "--wait", path.join(archive, "dSYMs")], { env: sentry.env });
    }
    await upload(ipa, key, { appleId, bundleId: variant.bundleId, version: opts.version, number });
    log(`${variant.bundleId} ${opts.version} is uploaded. TestFlight shows it after Apple processes it`);
  } finally {
    await free();
  }
}

try {
  await release(process.argv.slice(2));
} catch (error) {
  console.error(redact(`release: ${error.message}`));
  process.exitCode = 1;
}
