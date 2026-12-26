import fs from "node:fs";
import path from "node:path";
import { deleteImages, imageDigest, lastLine, listImages, loadImage, type RuntimeCtx } from "./container-runtime";
import type { DockerCtx } from "./postgres";
import { runCommand } from "./supervisor";

const SANDBOX_REPO = "skynet-local-sandbox";

/**
 * What scripts/build-sandbox-image.mjs writes next to the image tar. CI builds
 * the image from backend/Dockerfile for linux/arm64; the app never builds it.
 */
export interface SandboxImageInfo {
  /** `skynet-local-sandbox:<tag>`; the backend gets this form, because `container` does not resolve the digest form. */
  reference: string;
  /** The image manifest digest, `sha256:...`: the linux/arm64 variant digest after `image load`, not the index digest (SKY-1133). */
  digest: string;
}

/** Raised when the bundle has no sandbox image; onboarding shows `image_missing`. */
export class ImageMissingError extends Error {}

export function sandboxImageDir(resourcesDir: string): string {
  return path.join(resourcesDir, "sandbox-image");
}

/** An image for Docker also has `imageId`: Docker's older image store names an image by its config digest. */
function readImageInfo(dir: string): (SandboxImageInfo & { imageId?: string }) | null {
  try {
    const raw = JSON.parse(fs.readFileSync(path.join(dir, "image.json"), "utf8")) as Record<string, unknown>;
    const { reference, digest, imageId } = raw;
    if (typeof reference !== "string" || !reference.startsWith(`${SANDBOX_REPO}:`)) return null;
    if (typeof digest !== "string" || !/^sha256:[0-9a-f]{64}$/.test(digest)) return null;
    return { reference, digest, ...(typeof imageId === "string" && { imageId }) };
  } catch {
    return null;
  }
}

/**
 * Make sure the bundled sandbox image is loaded with the pinned digest, and
 * return its reference for APP_LOCAL_SANDBOX_IMAGE. The tag changes with each
 * build, so a new app never runs jobs in an image from an older backend. The
 * digest check catches a tag that some other load replaced.
 */
export async function ensureSandboxImage(ctx: RuntimeCtx, dir: string, logFile: string): Promise<string> {
  const info = readImageInfo(dir);
  const tar = path.join(dir, "image.tar");
  if (!info) throw new ImageMissingError("This build has no sandbox image (sandbox-image/image.json is missing or invalid).");
  if ((await imageDigest(ctx, info.reference)) !== info.digest) {
    if (!fs.existsSync(tar)) throw new ImageMissingError("This build has no sandbox image (sandbox-image/image.tar is missing).");
    const log = fs.createWriteStream(logFile, { flags: "a" });
    try {
      await loadImage(ctx, tar, log);
    } finally {
      log.end();
    }
    const loaded = await imageDigest(ctx, info.reference);
    if (loaded !== info.digest) {
      throw new Error(`The sandbox image ${info.reference} has digest ${loaded ?? "none"}, expected ${info.digest}.`);
    }
  }
  await removeOlderTags(ctx, info.reference);
  return info.reference;
}

/** Drop the images of earlier builds. A delete that fails (an image in use) is harmless. */
async function removeOlderTags(ctx: RuntimeCtx, keep: string): Promise<void> {
  const old = (await listImages(ctx)).filter((ref) => ref.startsWith(`${SANDBOX_REPO}:`) && ref !== keep);
  await deleteImages(ctx, old);
}

/**
 * The bundle's image folder for the processor type of the Docker engine. The
 * engine can differ from the app: an x64 app also runs on an Arm PC.
 */
export async function dockerSandboxImageDir(ctx: DockerCtx, resourcesDir: string): Promise<string> {
  const res = await runCommand(ctx.docker, ["version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"], { env: ctx.env, timeoutMs: 30_000 });
  if (res.code !== 0) throw new Error(`docker version failed: ${lastLine(res.stderr || res.stdout)}`);
  const engine = res.stdout.trim();
  if (engine !== "linux/amd64" && engine !== "linux/arm64") {
    throw new Error(`Skynet has no sandbox image for a ${engine} Docker engine. It needs Linux containers on amd64 or arm64.`);
  }
  return path.join(sandboxImageDir(resourcesDir), engine.slice("linux/".length));
}

/**
 * Load the bundled image into Docker when it is not there, and return its
 * Docker image id for APP_LOCAL_SANDBOX_IMAGE.
 */
export async function ensureDockerSandboxImage(ctx: DockerCtx, resourcesDir: string, logFile: string): Promise<string> {
  const dir = await dockerSandboxImageDir(ctx, resourcesDir);
  const info = readImageInfo(dir);
  const tar = path.join(dir, "image.tar");
  if (!info) throw new ImageMissingError(`This build has no sandbox image (${path.join(dir, "image.json")} is missing or invalid).`);
  // Docker's containerd image store uses the manifest digest as the id.
  const pinned = (id: string | null): id is string => id !== null && (id === info.digest || id === info.imageId);
  let id = await dockerImageId(ctx, info.reference);
  if (!pinned(id)) {
    if (!fs.existsSync(tar)) throw new ImageMissingError(`This build has no sandbox image (${tar} is missing).`);
    const log = fs.createWriteStream(logFile, { flags: "a" });
    try {
      const load = await runCommand(ctx.docker, ["load", "-i", tar], { env: ctx.env, timeoutMs: 60 * 60_000, log });
      if (load.code !== 0) throw new Error(`docker load failed: ${lastLine(load.stderr || load.stdout)}`);
    } finally {
      log.end();
    }
    id = await dockerImageId(ctx, info.reference);
    if (!pinned(id)) throw new Error(`The sandbox image ${info.reference} has id ${id ?? "none"}, expected ${info.imageId ?? info.digest}.`);
  }
  return id;
}

async function dockerImageId(ctx: DockerCtx, reference: string): Promise<string | null> {
  const res = await runCommand(ctx.docker, ["image", "inspect", "--format", "{{.Id}}", reference], { env: ctx.env, timeoutMs: 60_000 });
  return res.code === 0 ? res.stdout.trim() : null;
}
