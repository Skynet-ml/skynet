import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { beforeEach, expect, it, vi } from "vitest";
import { FEED_PACKAGES, signingKey, writeFeedManifests } from "../scripts/release-feed.mjs";

const pinned = vi.hoisted(() => ({ ed25519PublicKey: "" }));
vi.mock("../update-key.json", () => ({ default: pinned }));
const { verifyUpdate } = await import("../src/main/update-signature");
const { updateOffReason } = await import("../src/main/updater");

const pair = crypto.generateKeyPairSync("ed25519");
const publicText = (key: crypto.KeyObject) => key.export({ format: "der", type: "spki" }).toString("base64");
beforeEach(() => {
  pinned.ed25519PublicKey = publicText(pair.publicKey);
});

/** The feed answer for a release that the release script signed. */
function release(version: string, key = pair.privateKey) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-signature-"));
  try {
    for (const suffix of Object.values(FEED_PACKAGES)) fs.writeFileSync(path.join(dir, `Skynet-${version}-${suffix}`), suffix);
    const files = writeFeedManifests({ version, dist: dir, database: { engine: 191, revisions: ["a1"] }, key });
    const { sha512, signature, database } = JSON.parse(fs.readFileSync(files[1], "utf8"));
    return { name: version, sha512, signature, database };
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
const check = (update: Parameters<typeof verifyUpdate>[2], running = "1.2.3") => () => verifyUpdate("linux-appimage", running, update);

it("accepts what the release script signs", () => {
  expect(check(release("1.2.4"))).not.toThrow();
  expect(check(release("1.10.0"), "1.9.9")).not.toThrow();
  expect(check(release("1.3.0-preview.20270102.1"), "1.3.0-preview.20270101.2")).not.toThrow();
});

it("refuses a signature of another key, and a change of any signed value", () => {
  const wrong = "is wrong";
  expect(check(release("1.2.4", crypto.generateKeyPairSync("ed25519").privateKey))).toThrow(wrong);
  const signed = release("1.2.4");
  expect(check({ ...signed, sha512: `${"A".repeat(86)}==` })).toThrow(wrong);
  expect(check({ ...signed, name: "1.2.5" })).toThrow(wrong);
  expect(check({ ...signed, database: { engine: 999, revisions: [] } })).toThrow(wrong);
  expect(() => verifyUpdate("linux-deb", "1.2.3", signed)).toThrow(wrong);
});

it("refuses a build without a signature or a digest", () => {
  expect(check({ ...release("1.2.4"), signature: undefined })).toThrow("has no signature");
  expect(check({ ...release("1.2.4"), sha512: undefined })).toThrow("has no signature");
});

it("refuses an old signed build, except after a change of the channel", () => {
  for (const old of ["1.2.2", "1.2.3", "0.9.9"]) expect(check(release(old))).toThrow("is not newer");
  expect(check(release("1.3.0-preview.20270101.1"), "1.3.0-preview.20270101.2")).toThrow("is not newer");
  expect(check(release("1.2.2"), "1.3.0-preview.20270101.1")).not.toThrow();
});

it("installs nothing without a key, and with a key of another type", () => {
  const on = { isPackaged: true, env: {}, teamId: null, installer: "win32" as const };
  expect(updateOffReason(on)).toBeNull();
  const signed = release("1.2.4");
  pinned.ed25519PublicKey = publicText(crypto.generateKeyPairSync("ec", { namedCurve: "P-256" }).publicKey);
  expect(check(signed)).toThrow("not an Ed25519 key");
  pinned.ed25519PublicKey = "";
  expect(check(signed)).toThrow("no key for updates");
  expect(updateOffReason(on)).toBe("this build has no key to check an update with");
});

it("signs a release only with the key that the apps know", () => {
  const pem = pair.privateKey.export({ format: "pem", type: "pkcs8" }).toString();
  expect(signingKey(pem, pinned.ed25519PublicKey)?.asymmetricKeyType).toBe("ed25519");
  expect(signingKey("", "")).toBeNull();
  expect(() => signingKey("", pinned.ed25519PublicKey)).toThrow("set SKYNET_UPDATE_SIGNING_KEY");
  expect(() => signingKey(pem, "")).toThrow("is not the Ed25519 key");
});

it.each(["1.2", "v1.2.4", "1.2.4-rc.1", "1.2.4-preview.1", "1.2.4\n"])("the release script signs no version %j, which the feed does not read", (version) => {
  expect(() => release(version)).toThrow("is not MAJOR.MINOR.PATCH");
});
