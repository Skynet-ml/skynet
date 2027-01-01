// Write the update manifests of the Windows and Linux files of one release. It
// uploads nothing: a person puts the files in the releases bucket (README.md,
// Shipping an update).
//
//   node scripts/release-feed.mjs <version> [dist folder]
import { createHash } from "node:crypto";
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
 * @param {{ version: string, dist: string, stage: string, now?: Date }} options
 * @returns {string[]} The manifest files, one for each package.
 */
export function writeFeedManifests({ version, dist, stage, now = new Date() }) {
  const database = manifestDatabase(stage);
  return Object.entries(FEED_PACKAGES).map(([folder, suffix]) => {
    const name = `Skynet-${version}-${suffix}`;
    const sha512 = createHash("sha512").update(fs.readFileSync(path.join(dist, name))).digest("base64");
    const out = path.join(dist, `latest-${folder.replace("/", "-")}.json`);
    fs.writeFileSync(out, `${JSON.stringify({ version, key: `${folder}/${name}`, notes: "", pub_date: now.toISOString(), sha512, database }, null, 2)}\n`);
    return out;
  });
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [version, dist = path.join(desktopDir, "dist")] = process.argv.slice(2);
  if (!version) {
    console.error("usage: release-feed.mjs <version> [dist folder]");
    process.exit(2);
  }
  for (const file of writeFeedManifests({ version, dist, stage: path.join(desktopDir, "stage") })) console.log(file);
}
