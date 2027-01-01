#!/usr/bin/env node
// Build the local sandbox image from backend/Dockerfile for linux/arm64 as an
// OCI tar, and record its digest.
//   node scripts/build-sandbox-image.mjs <out dir> [tag]
// Writes <out dir>/image.tar and <out dir>/image.json ({ reference, digest, tarSha256 }).
// bundle-resources.mjs stages them when SKYNET_SANDBOX_IMAGE_DIR=<out dir>.
// Windows and Linux apps: node scripts/build-sandbox-image.mjs <out dir> [tag] --arch amd64
// Run it once for amd64 and once for arm64. It writes <out dir>/<arch>/image.tar
// and image.json, which also has the imageId that Docker shows for the image.
// Needs Docker with a buildx builder that exports OCI (the docker-container
// driver, as docker/setup-buildx-action creates). Run it on a host with the
// processor type of the image, so no emulation is needed.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = path.resolve(desktopDir, "..");
const REPO = "skynet-local-sandbox";

const { values, positionals } = parseArgs({ allowPositionals: true, options: { arch: { type: "string" } } });
const { arch } = values;
if (!positionals[0] || (arch !== undefined && !["amd64", "arm64"].includes(arch))) {
  console.error("usage: build-sandbox-image.mjs <out dir> [tag] [--arch amd64|arm64]");
  process.exit(2);
}
const outDir = arch ? path.join(positionals[0], arch) : positionals[0];
const tag = positionals[1] || execFileSync("git", ["rev-parse", "--short=12", "HEAD"], { cwd: repoRoot, encoding: "utf8" }).trim();
if (!/^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$/.test(tag)) throw new Error(`not a valid image tag: ${tag}`);
const reference = `${REPO}:${tag}`;

fs.mkdirSync(outDir, { recursive: true });
const tar = path.resolve(outDir, "image.tar");
fs.rmSync(tar, { force: true });
// No provenance or SBOM: they turn the export into a multi-entry index, and
// the app compares one image digest.
execFileSync(
  "docker",
  [
    "buildx",
    "build",
    "--platform",
    `linux/${arch ?? "arm64"}`,
    "--provenance=false",
    "--sbom=false",
    "--output",
    // The older image store of Docker loads only a tar with a manifest.json, which the docker type adds.
    `type=${arch ? "docker" : "oci"},dest=${tar},name=${reference}`,
    "--file",
    path.join(repoRoot, "backend", "Dockerfile"),
    path.join(repoRoot, "backend"),
  ],
  { stdio: "inherit" },
);

// index.json at the root of the OCI layout names the image. Its descriptor
// digest is the manifest digest, which `container image inspect` reports as
// the linux/arm64 variant digest after `image load` (SKY-1133).
const readJson = (name) => JSON.parse(execFileSync("tar", ["-xOf", tar, name], { encoding: "utf8" }));
const index = readJson("index.json");
const manifests = index.manifests ?? [];
if (manifests.length !== 1) throw new Error(`expected one image in ${tar}, found ${manifests.length}`);
const digest = manifests[0].digest;
if (!/^sha256:[0-9a-f]{64}$/.test(digest)) throw new Error(`unexpected digest in index.json: ${digest}`);

// The older image store of Docker names an image by its config digest.
const imageId = arch ? readJson(`blobs/sha256/${digest.slice("sha256:".length)}`).config.digest : undefined;
if (arch && !/^sha256:[0-9a-f]{64}$/.test(imageId)) throw new Error(`unexpected config digest: ${imageId}`);

const hash = createHash("sha256");
for await (const chunk of fs.createReadStream(tar)) hash.update(chunk);
const info = { reference, digest, imageId, tarSha256: hash.digest("hex") };
fs.writeFileSync(path.join(outDir, "image.json"), `${JSON.stringify(info, null, 2)}\n`);
console.log(`built ${reference} ${digest}`);
