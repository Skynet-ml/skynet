import fs from "node:fs";
import path from "node:path";
import { deleteImages, imageDigest, listImages, loadImage, type RuntimeCtx } from "./container-runtime";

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

function readImageInfo(dir: string): SandboxImageInfo | null {
  try {
    const raw = JSON.parse(fs.readFileSync(path.join(dir, "image.json"), "utf8")) as Record<string, unknown>;
    const { reference, digest } = raw;
    if (typeof reference !== "string" || !reference.startsWith(`${SANDBOX_REPO}:`)) return null;
    if (typeof digest !== "string" || !/^sha256:[0-9a-f]{64}$/.test(digest)) return null;
    return { reference, digest };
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
export async function ensureSandboxImage(ctx: RuntimeCtx, dir: string, logFile: string, keepOlder = false): Promise<string> {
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
  if (!keepOlder) await removeOlderTags(ctx, info.reference);
  return info.reference;
}

/** Drop the images of earlier builds. A delete that fails (an image in use) is harmless. */
async function removeOlderTags(ctx: RuntimeCtx, keep: string): Promise<void> {
  const old = (await listImages(ctx)).filter((ref) => ref.startsWith(`${SANDBOX_REPO}:`) && ref !== keep);
  await deleteImages(ctx, old);
}
