// Write the update manifests of the Windows and Linux files of one release. It
// uploads nothing: a person puts the files in the releases bucket (README.md,
// Shipping an update).
//
//   node scripts/release-feed.mjs <version> [dist folder]
//
// SKYNET_UPDATE_SIGNING_KEY holds the private key (README.md, The key of the updates).
import { createHash, createPrivateKey, createPublicKey, sign } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { manifestDatabase } from "./release-database.mjs";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

/** The feed folder of each package (backend/core/api/routers/desktop_updates.py) and the end of its file name. */
export const FEED_PACKAGES = {
  "win32/x64": "win-x64.exe",
  "linux-appimage/x64": "linux-x86_64.AppImage",
  "linux-deb/x64": "linux-amd64.deb",
};

/**
 * The private key, or null while the apps have no key and so install no update.
 *
 * @param {string} pem
 * @param {string} publicKey The key of update-key.json.
 */
export function signingKey(pem, publicKey) {
  if (!pem && !publicKey) return null;
  if (!pem) throw new Error("update-key.json has a public key, so set SKYNET_UPDATE_SIGNING_KEY");
  const key = createPrivateKey(pem);
  // The apps would refuse each update that another key signs.
  if (key.asymmetricKeyType !== "ed25519" || createPublicKey(key).export({ format: "der", type: "spki" }).toString("base64") !== publicKey)
    throw new Error("SKYNET_UPDATE_SIGNING_KEY is not the Ed25519 key of update-key.json");
  return key;
}

/**
 * @param {{ version: string, dist: string, stage: string, key: import("node:crypto").KeyObject | null, now?: Date }} options
 * @returns {string[]} The manifest files, one for each package.
 */
export function writeFeedManifests({ version, dist, stage, key: privateKey, now = new Date() }) {
  const database = manifestDatabase(stage);
  return Object.entries(FEED_PACKAGES).map(([folder, suffix]) => {
    const name = `Skynet-${version}-${suffix}`;
    const sha512 = createHash("sha512").update(fs.readFileSync(path.join(dist, name))).digest("base64");
    // The same text as in src/main/update-signature.ts.
    const text = ["skynet-update", folder.split("/")[0], version, sha512, JSON.stringify(database)].join("\n");
    const signature = privateKey ? sign(null, Buffer.from(text), privateKey).toString("base64") : undefined;
    const out = path.join(dist, `latest-${folder.replace("/", "-")}.json`);
    fs.writeFileSync(out, `${JSON.stringify({ version, key: `${folder}/${name}`, notes: "", pub_date: now.toISOString(), sha512, signature, database }, null, 2)}\n`);
    return out;
  });
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [version, dist = path.join(desktopDir, "dist")] = process.argv.slice(2);
  if (!version) {
    console.error("usage: release-feed.mjs <version> [dist folder]");
    process.exit(2);
  }
  const { ed25519PublicKey } = JSON.parse(fs.readFileSync(path.join(desktopDir, "update-key.json"), "utf8"));
  const key = signingKey(process.env.SKYNET_UPDATE_SIGNING_KEY ?? "", ed25519PublicKey);
  if (!key) console.error("update-key.json has no key: these files have no signature, and no app installs them");
  for (const file of writeFeedManifests({ version, dist, stage: path.join(desktopDir, "stage"), key })) console.log(file);
}
