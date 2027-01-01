// Write the update manifests of the Windows and Linux files of one release. It
// uploads nothing: a person puts the files in the releases bucket (README.md,
// Shipping an update).
//
//   node scripts/release-feed.mjs <version> <dist folder> <number of the last change of the engine's database>
//
// Only built-in modules of Node: the job that has the key installs no package.
// SKYNET_UPDATE_SIGNING_KEY holds the private key (README.md, The key of the updates).
import { createHash, createPrivateKey, createPublicKey, sign } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { alembicRevisions } from "./release-database.mjs";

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
 * @param {{ version: string, dist: string, database: { engine: number, revisions: string[] }, key: import("node:crypto").KeyObject | null, now?: Date }} options
 * @returns {string[]} The manifest files, one for each package.
 */
export function writeFeedManifests({ version, dist, database, key: privateKey, now = new Date() }) {
  // The apps and backend/core/api/routers/desktop_updates.py read no other version, so a feed with one offers nothing.
  if (!/^\d{1,6}\.\d{1,6}\.\d{1,6}(-preview\.\d{8}\.\d{1,6})?$/.test(version))
    throw new Error(`version ${JSON.stringify(version)} is not MAJOR.MINOR.PATCH or MAJOR.MINOR.PATCH-preview.YYYYMMDD.N`);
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
  const [version, dist, migration] = process.argv.slice(2);
  if (!version || !dist || !/^\d+$/.test(migration ?? "")) {
    console.error("usage: release-feed.mjs <version> <dist folder> <number of the last change of the engine's database>");
    process.exit(2);
  }
  const { ed25519PublicKey } = JSON.parse(fs.readFileSync(path.join(desktopDir, "update-key.json"), "utf8"));
  const key = signingKey(process.env.SKYNET_UPDATE_SIGNING_KEY ?? "", ed25519PublicKey);
  if (!key) console.error("update-key.json has no key: these files have no signature, and no app installs them");
  // From this checkout, and not from a file that a build job made.
  const database = { engine: Number(migration), revisions: alembicRevisions(path.join(desktopDir, "..", "backend")).revisions };
  for (const file of writeFeedManifests({ version, dist, database, key })) console.log(file);
}
