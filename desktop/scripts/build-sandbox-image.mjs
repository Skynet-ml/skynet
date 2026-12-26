#!/usr/bin/env node
// Build the local sandbox image from backend/Dockerfile as a tar, and record its digest.
//   node scripts/build-sandbox-image.mjs <out dir> [tag] [--arch arm64|amd64]
// arm64, the default, is for the Mac app: an OCI tar for Apple `container`.
// amd64 is for the Windows app: a tar that `docker load` reads.
// Writes <out dir>/image.tar and <out dir>/image.json ({ reference, digest, tarSha256 }).
// The amd64 image.json also has the platform and imageId, the config digest: Docker's
// older image store names an image by it.
// bundle-resources.mjs stages them when SKYNET_SANDBOX_IMAGE_DIR=<out dir>.
// Needs Docker with a buildx builder that exports OCI (the docker-container
// driver, as docker/setup-buildx-action creates). Run it on a host with the CPU
// of the image, so no emulation is needed.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = path.resolve(desktopDir, "..");
const REPO = "skynet-local-sandbox";

const { values, positionals } = parseArgs({ allowPositionals: true, options: { arch: { type: "string", default: "arm64" } } });
const outDir = positionals[0];
const forDocker = values.arch === "amd64";
if (!outDir || (!forDocker && values.arch !== "arm64")) {
  console.error("usage: build-sandbox-image.mjs <out dir> [tag] [--arch arm64|amd64]");
  process.exit(2);
}
const platform = `linux/${values.arch}`;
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
    platform,
    "--provenance=false",
    "--sbom=false",
    "--output",
    `type=${forDocker ? "docker" : "oci"},dest=${tar},name=${reference}`,
    "--file",
    path.join(repoRoot, "backend", "Dockerfile"),
    path.join(repoRoot, "backend"),
  ],
  { stdio: "inherit" },
);

// index.json at the root of the OCI layout names the image. Its descriptor
// digest is the manifest digest, which `container image inspect` reports as
// the linux/arm64 variant digest after `image load` (SKY-1133).
const index = JSON.parse(execFileSync("tar", ["-xOf", tar, "index.json"], { encoding: "utf8" }));
const manifests = index.manifests ?? [];
if (manifests.length !== 1) throw new Error(`expected one image in ${tar}, found ${manifests.length}`);
const digest = manifests[0].digest;
if (!/^sha256:[0-9a-f]{64}$/.test(digest)) throw new Error(`unexpected digest in index.json: ${digest}`);

/** Read the image id for Docker's older store: manifest.json names the config file by its SHA-256. */
function dockerImageId() {
  const [image] = JSON.parse(execFileSync("tar", ["-xOf", tar, "manifest.json"], { encoding: "utf8" }));
  const id = /[0-9a-f]{64}/.exec(image.Config)?.[0];
  if (!id) throw new Error(`unexpected config in manifest.json: ${image.Config}`);
  return `sha256:${id}`;
}

const hash = createHash("sha256");
for await (const chunk of fs.createReadStream(tar)) hash.update(chunk);
const info = { reference, digest, tarSha256: hash.digest("hex"), ...(forDocker && { platform, imageId: dockerImageId() }) };
fs.writeFileSync(path.join(outDir, "image.json"), `${JSON.stringify(info, null, 2)}\n`);
console.log(`built ${reference} ${digest}`);
