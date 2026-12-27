import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { generateKeyPairSync, verify } from "node:crypto";
import { once } from "node:events";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";

const ISSUER = "11111111-2222-3333-4444-555555555555";
const KEY_ID = "ABCDE12345";
const AUTH_TOKEN = "sentry-auth-".padEnd(30, "x");
const DSN_USER = "d".repeat(32);
const DSN = `https://${DSN_USER}@sentry.example.com/1`;
const STAGING = {
  CFBundleIdentifier: "com.skynetml.ios.staging",
  SkynetAPIHost: "api-staging.skynetml.com",
  SkynetURLScheme: "skynet-ios-staging",
  CFBundleURLTypes: [{ CFBundleURLSchemes: ["skynet-ios-staging"] }],
  ITSAppUsesNonExemptEncryption: false,
};
const PRODUCTION = {
  ...STAGING,
  CFBundleIdentifier: "com.skynetml.ios",
  SkynetAPIHost: "api.skynetml.com",
  SkynetURLScheme: "skynet-ios",
  CFBundleURLTypes: [{ CFBundleURLSchemes: ["skynet-ios"] }],
};
const MANIFEST = { NSPrivacyAccessedAPITypes: [{}] };

// The fake xcodebuild writes the app of app.json, with the version of the archive
// command. The fake archive of the app is a folder, and the fake unzip copies it.
const XCODEBUILD = `
arg() { local name=$1; shift; while [ $# -gt 0 ]; do [ "$1" = "$name" ] && echo "$2"; shift; done; }
set_value() { local name=$1 a; shift; for a in "$@"; do case "$a" in "$name="*) echo "\${a#*=}";; esac; done; }
case "$1" in
archive)
  mkdir -p "$(arg -archivePath "$@")/dSYMs"
  set_value MARKETING_VERSION "$@" >"$FAKE/version"
  set_value CURRENT_PROJECT_VERSION "$@" >"$FAKE/number"
  set_value APP_SENTRY_DSN "$@" >"$FAKE/dsn";;
-exportArchive)
  app="$(arg -exportPath "$@")/Skynet.ipa/Payload/Skynet.app"
  mkdir -p "$app"
  node -e '
    const fs = require("fs"), dir = process.env.FAKE, read = (name) => fs.readFileSync(dir + "/" + name, "utf8").trim();
    const { info, manifest } = JSON.parse(read("app.json"));
    const values = { CFBundleShortVersionString: read("version"), CFBundleVersion: read("number"), SkynetSentryDSN: read("dsn"), ...info };
    fs.writeFileSync(process.argv[1] + "/Info.plist", JSON.stringify(values));
    if (manifest) fs.writeFileSync(process.argv[1] + "/PrivacyInfo.xcprivacy", JSON.stringify(manifest));
  ' "$app";;
esac`;
const TOOLS = {
  xcodebuild: XCODEBUILD,
  xcodegen: "",
  xcrun: "",
  codesign: "",
  "sentry-cli": 'echo "token $SENTRY_AUTH_TOKEN org $SENTRY_ORG"',
  plutil: 'cat "${@: -1}"',
  unzip: 'mkdir -p "$4" && cp -R "$2/." "$4"',
};

// Replaces fetch in the script, so no test talks to Apple.
const FETCH = `
import fs from "node:fs";
const fake = process.env.FAKE;
globalThis.fetch = async (url, { headers }) => {
  fs.appendFileSync(fake + "/requests", JSON.stringify({ url: String(url), authorization: headers.authorization }) + "\\n");
  const { status = 200, apps, pages } = JSON.parse(fs.readFileSync(fake + "/apple.json", "utf8"));
  const { pathname, searchParams } = new URL(url);
  const page = Number(searchParams.get("cursor") ?? 0);
  const body = pathname === "/v1/apps"
    ? { data: apps.map((bundleId, index) => ({ id: "app" + index, attributes: { bundleId } })) }
    : {
        data: pages[page].map((version) => ({ attributes: { version } })),
        links: pages[page + 1] ? { next: "https://api.appstoreconnect.apple.com/v1/preReleaseVersions?cursor=" + (page + 1) } : {},
      };
  return new Response(JSON.stringify(body), { status });
};`;

const { privateKey, publicKey } = generateKeyPairSync("ec", {
  namedCurve: "P-256",
  privateKeyEncoding: { type: "pkcs8", format: "pem" },
  publicKeyEncoding: { type: "spki", format: "pem" },
});

async function freePort() {
  const server = net.createServer().listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address();
  await new Promise((resolve) => server.close(resolve));
  return String(port);
}

/** Runs the script in a temporary repository with fake tools. `leak` makes each tool print the key and its arguments. */
async function release(t, args, options = {}) {
  const { info = STAGING, manifest = MANIFEST, pages = [["0.0.9"]], apps, status, env = {}, tools = {} } = options;
  const { dirty = false, keyInRepository = false, leak = false } = options;
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "ios-release-")));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const [repo, bin, fake] = ["repo", "bin", "fake"].map((name) => path.join(root, name));
  fs.mkdirSync(bin);
  fs.mkdirSync(fake);
  fs.cpSync(import.meta.dirname, path.join(repo, "ios/scripts"), { recursive: true });
  fs.rmSync(path.join(repo, "ios/scripts/generate.d"), { recursive: true });
  fs.mkdirSync(path.join(repo, "ios/scripts/generate.d"));
  fs.writeFileSync(path.join(repo, ".gitignore"), "ios/**/DerivedData/\n*.p8\n");
  const git = (...command) =>
    execFileSync("git", ["-C", repo, "-c", "user.name=test", "-c", "user.email=test@example.com", ...command]);
  git("init", "-q");
  git("add", "-A");
  git("-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "commit", "-qm", "test");
  if (dirty) fs.writeFileSync(path.join(repo, "new.txt"), "");

  const keyFile = path.join(keyInRepository ? repo : root, `AuthKey_${KEY_ID}.p8`);
  fs.writeFileSync(keyFile, privateKey);
  fs.writeFileSync(path.join(fake, "app.json"), JSON.stringify({ info, manifest }));
  fs.writeFileSync(path.join(fake, "apple.json"), JSON.stringify({ status, apps: apps ?? [info.CFBundleIdentifier], pages }));
  fs.writeFileSync(path.join(fake, "calls"), "");
  fs.writeFileSync(path.join(fake, "fetch.mjs"), FETCH);
  for (const [name, body] of Object.entries({ ...TOOLS, ...tools })) {
    const print = leak && !["plutil", "unzip"].includes(name) ? `for out in 1 2; do cat "${keyFile}"; echo "args: $*"; env; done >&2` : "";
    fs.writeFileSync(path.join(bin, name), `#!/bin/bash\necho "${name} $*" >>"$FAKE/calls"\n${print}\n${body}\n`, { mode: 0o755 });
  }

  const child = spawn(process.execPath, ["--import", path.join(fake, "fetch.mjs"), path.join(repo, "ios/scripts/release.mjs"), ...args], {
    env: {
      PATH: `${bin}:${path.dirname(process.execPath)}:/usr/bin:/bin`,
      HOME: root,
      FAKE: fake,
      SKYNET_IOS_LOCK_PORT: await freePort(),
      APP_STORE_CONNECT_KEY_PATH: keyFile,
      APP_STORE_CONNECT_ISSUER_ID: ISSUER,
      APPLE_TEAM_ID: "TEAM123456",
      ...env,
    },
  });
  let output = "";
  child.stdout.on("data", (data) => (output += data));
  child.stderr.on("data", (data) => (output += data));
  const [code] = await once(child, "close");
  const lines = (name) => {
    const file = path.join(fake, name);
    return fs.existsSync(file) ? fs.readFileSync(file, "utf8").trim().split("\n").filter(Boolean) : [];
  };
  return { code, output, calls: lines("calls"), requests: lines("requests").map((line) => JSON.parse(line)) };
}

const uploads = (calls) => calls.filter((call) => /^xcrun altool|debug-files/.test(call));
const builds = (calls) => calls.filter((call) => /^xcodebuild (archive|-exportArchive)/.test(call));

async function refused(t, args, options, message, { built = false } = {}) {
  const { code, output, calls } = await release(t, args, options);
  assert.equal(code, 1, output);
  assert.match(output, message);
  assert.deepEqual(uploads(calls), []);
  if (!built) assert.deepEqual(builds(calls), []);
}

const STAGING_RUN = ["0.1.0", "--env", "staging"];
const SENTRY = { SENTRY_DSN: DSN, SENTRY_AUTH_TOKEN: AUTH_TOKEN, SENTRY_ORG: "org", SENTRY_PROJECT: "project" };

test("a release archives, exports, checks and uploads the staging app", async (t) => {
  const { code, output, calls } = await release(t, STAGING_RUN);
  assert.equal(code, 0, output);
  const [archive] = builds(calls);
  assert.match(archive, /-scheme Skynet-Staging .*MARKETING_VERSION=0\.1\.0 CURRENT_PROJECT_VERSION=\d{12} DEVELOPMENT_TEAM=TEAM123456/);
  assert.deepEqual(builds(calls).map((call) => call.includes("-skipPackagePluginValidation")), [true, false]);
  const day = new Date().toISOString().slice(0, 10).replaceAll("-", "");
  assert.ok(archive.includes(`CURRENT_PROJECT_VERSION=${day}`));
  const [number] = /\d{12}/.exec(archive);
  assert.match(
    calls.at(-1),
    new RegExp(
      "^xcrun altool --upload-package \\S*Skynet\\.ipa --type ios --apple-id app\\d --bundle-id com\\.skynetml\\.ios\\.staging " +
        `--bundle-version ${number} --bundle-short-version-string 0\\.1\\.0 `,
    ),
  );
  assert.match(output, /SENTRY_DSN is not set/);
});

test("the default is the production app", async (t) => {
  const { code, output, calls } = await release(t, ["0.1.0"], { info: PRODUCTION });
  assert.equal(code, 0, output);
  assert.match(builds(calls)[0], /-scheme Skynet -/);
});

test("a dry run checks the app and uploads nothing", async (t) => {
  const { code, output, calls } = await release(t, [...STAGING_RUN, "--dry-run"], { env: SENTRY });
  assert.equal(code, 0, output);
  assert.equal(builds(calls).length, 2);
  assert.ok(calls.some((call) => call.startsWith("codesign --verify")));
  assert.deepEqual(uploads(calls), []);
  assert.match(output, /checked .*Skynet\.ipa/);
});

test("the symbols go to Sentry before the app goes to Apple", async (t) => {
  const { code, output, calls } = await release(t, STAGING_RUN, { env: SENTRY });
  assert.equal(code, 0, output);
  assert.deepEqual(uploads(calls).map((call) => call.split(" ")[0]), ["sentry-cli", "xcrun"]);
  assert.match(uploads(calls)[0], /Skynet\.xcarchive\/dSYMs$/);
});

test("wrong arguments are refused", async (t) => {
  const cases = [[], ["1.0"], ["v1.0.0"], ["01.0.0"], ["1.0.0", "2.0.0"], ["1.0.0", "--env"], ["1.0.0", "--env", "test"], ["1.0.0", "--dryrun"], ["1.0.0", "--env=staging"]];
  for (const args of cases) await refused(t, args, {}, /usage: release\.mjs/);
});

test("an old version is refused, also from a later page", async (t) => {
  await refused(t, STAGING_RUN, { pages: [["0.1.0"]] }, /0\.1\.0 is not newer than the released 0\.1\.0/);
  await refused(t, STAGING_RUN, { pages: [["0.0.2"], ["0.10.0", "0.9.0"]] }, /not newer than the released 0\.10\.0/);
});

test("the first version of an app needs no released version", async (t) => {
  assert.equal((await release(t, STAGING_RUN, { pages: [[]] })).code, 0);
});

test("an unknown last version is refused", async (t) => {
  await refused(t, STAGING_RUN, { status: 401 }, /answered 401/);
  await refused(t, STAGING_RUN, { apps: ["com.skynetml.ios.staging.other"] }, /has no app com\.skynetml\.ios\.staging\b/);
});

test("Apple gets a short token with a valid signature", async (t) => {
  const { requests } = await release(t, [...STAGING_RUN, "--dry-run"]);
  const [header, payload, signature] = requests[0].authorization.replace("Bearer ", "").split(".");
  const decode = (text) => JSON.parse(Buffer.from(text, "base64url"));
  assert.deepEqual(decode(header), { alg: "ES256", kid: KEY_ID, typ: "JWT" });
  assert.equal(decode(payload).aud, "appstoreconnect-v1");
  assert.equal(decode(payload).exp - decode(payload).iat, 300);
  const key = { key: publicKey, dsaEncoding: "ieee-p1363" };
  assert.ok(verify("sha256", Buffer.from(`${header}.${payload}`), key, Buffer.from(signature, "base64url")));
});

test("a dirty worktree is refused", (t) => refused(t, STAGING_RUN, { dirty: true }, /not clean:\n.*new\.txt/));

test("a key in the repository is refused", (t) =>
  refused(t, STAGING_RUN, { keyInRepository: true }, /key is in the repository/));

test("a missing setting is refused", async (t) => {
  await refused(t, STAGING_RUN, { env: { APP_STORE_CONNECT_KEY_PATH: "" } }, /set APP_STORE_CONNECT_KEY_PATH/);
  await refused(t, STAGING_RUN, { env: { APPLE_TEAM_ID: "" } }, /set APPLE_TEAM_ID/);
  await refused(t, STAGING_RUN, { env: { SENTRY_DSN: DSN } }, /set SENTRY_AUTH_TOKEN/);
});

test("a wrong app is refused before the upload", async (t) => {
  const cases = [
    [{ info: { ...STAGING, CFBundleIdentifier: "com.skynetml.ios" }, apps: ["com.skynetml.ios.staging"] }, /has CFBundleIdentifier "com\.skynetml\.ios"/],
    [{ info: { ...STAGING, SkynetAPIHost: "api.skynetml.com" } }, /has SkynetAPIHost "api\.skynetml\.com"/],
    [{ info: { ...STAGING, CFBundleShortVersionString: "1.0.0" } }, /has CFBundleShortVersionString "1\.0\.0"/],
    [{ info: { ...STAGING, CFBundleVersion: "1" } }, /has CFBundleVersion "1"/],
    [{ info: { ...STAGING, CFBundleURLTypes: [] } }, /opens the URL schemes/],
    [{ info: { ...STAGING, SkynetSentryDSN: "" }, env: SENTRY }, /has SkynetSentryDSN "", expected "\[secret\]"/],
    [{ info: { ...STAGING, ITSAppUsesNonExemptEncryption: undefined } }, /no encryption answer/],
    [{ manifest: null }, /no privacy manifest/],
    [{ manifest: {} }, /no API reasons/],
    [{ tools: { codesign: "echo broken signature >&2; exit 1" } }, /broken signature/],
  ];
  for (const [options, message] of cases) await refused(t, STAGING_RUN, options, message, { built: true });
});

test("a failed upload is a failure, also with exit code 0", async (t) => {
  for (const body of ["exit 1", 'echo "*** Error: Error uploading"', 'echo "UPLOAD FAILED with 1 error" >&2']) {
    assert.equal((await release(t, STAGING_RUN, { tools: { xcrun: body } })).code, 1);
  }
});

test("no output has a key value, also when each tool prints them and fails", async (t) => {
  const body = privateKey.split("\n").filter((line) => line && !line.startsWith("-----"));
  const secrets = [...body, ISSUER, KEY_ID, AUTH_TOKEN, DSN, DSN_USER];
  const fails = Object.keys(TOOLS).map((name) => ({ [name]: `cat "$FAKE/../AuthKey_${KEY_ID}.p8" >&2; exit 1` }));
  for (const tools of [{}, ...fails]) {
    const { code, output } = await release(t, STAGING_RUN, { leak: true, env: SENTRY, tools });
    assert.equal(code, Object.keys(tools).length ? 1 : 0, output);
    for (const secret of secrets) assert.ok(!output.includes(secret), `the output has ${secret.slice(0, 4)}…`);
  }
  assert.match((await release(t, STAGING_RUN, { leak: true, env: SENTRY })).output, /\[secret\]/);
});
