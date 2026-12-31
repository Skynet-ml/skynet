/*
 * Makes a picture small enough for a CLI, as T3 does: at most 2000 pixels on a side, then lower quality, then smaller.
 */
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { readImageColorSpace } from "./image-color-space.ts";

const MAX_EDGE = 2000;
/** A larger picture can use up the memory of the window when it opens. */
export const MAX_SOURCE_BYTES = 50 * 1024 * 1024;
const QUALITIES = [0.92, 0.85, 0.78, 0.68] as const;
const SCALES = [1, 0.75, 0.55] as const;
const MAX_NAME = 255;

export type FitImageResult = { file: File } | { problem: "too_large" | "unreadable" };

const EXTENSIONS: Record<string, string> = { "image/webp": ".webp", "image/jpeg": ".jpg" };

function renamed(name: string, type: string): string {
  const extension = EXTENSIONS[type]!;
  const dot = name.lastIndexOf(".");
  const base = (dot > 0 ? name.slice(0, dot) : name).slice(0, MAX_NAME - extension.length);
  // The cut must not leave half of an emoji.
  return `${/[\uD800-\uDBFF]$/.test(base) ? base.slice(0, -1) : base}${extension}`;
}

/** The picture at this size, or null when the browser cannot draw it. */
function draw(bitmap: ImageBitmap, edge: number, colorSpace: PredefinedColorSpace) {
  const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height));
  const width = Math.max(1, Math.round(bitmap.width * scale));
  const height = Math.max(1, Math.round(bitmap.height * scale));
  const canvas = new OffscreenCanvas(width, height);
  const context = canvas.getContext("2d", { colorSpace });
  if (!context) return null;
  context.imageSmoothingQuality = "high";
  return {
    paint: (background?: string) => {
      if (background) {
        context.fillStyle = background;
        context.fillRect(0, 0, width, height);
      }
      context.drawImage(bitmap, 0, 0, width, height);
    },
    /** Null when the browser cannot write this type. */
    encode: async (type: string, quality: number) => {
      const blob = await canvas.convertToBlob({ type, quality });
      return blob.type === type ? blob : null;
    },
  };
}

async function smaller(bitmap: ImageBitmap, edge: number, colorSpace: PredefinedColorSpace, maxBytes: number) {
  const target = draw(bitmap, edge, colorSpace);
  if (!target) return null;
  const type = (await target.encode("image/webp", QUALITIES[0])) ? "image/webp" : "image/jpeg";
  // JPEG has no transparent parts, and they would become black.
  target.paint(type === "image/jpeg" ? "#ffffff" : undefined);
  for (const quality of QUALITIES) {
    const blob = await target.encode(type, quality);
    if (!blob) return null;
    if (blob.size <= maxBytes) return blob;
  }
  return null;
}

/** Makes a picture fit in `maxBytes`, and a PNG or a JPEG also in 2000 pixels. A picture that fits stays as it is. */
export async function fitImage(file: File, maxBytes: number): Promise<FitImageResult> {
  if (file.size > MAX_SOURCE_BYTES) return { problem: "too_large" };
  if (typeof createImageBitmap !== "function" || typeof OffscreenCanvas !== "function")
    return file.size > maxBytes ? { problem: "too_large" } : { file };
  let bitmap: ImageBitmap;
  let colorSpace: PredefinedColorSpace;
  try {
    colorSpace = await readImageColorSpace(file);
    bitmap = await createImageBitmap(file);
  } catch {
    return { problem: "unreadable" };
  }
  try {
    const longest = Math.max(bitmap.width, bitmap.height);
    let fits = file.size <= maxBytes;
    if (longest > MAX_EDGE && (file.type === "image/png" || file.type === "image/jpeg")) {
      try {
        const target = draw(bitmap, MAX_EDGE, colorSpace);
        target?.paint();
        const blob = await target?.encode(file.type, QUALITIES[0]);
        if (blob && blob.size <= maxBytes) return { file: new File([blob], file.name, { type: blob.type }) };
        // The smaller picture can need more bytes than the first one, and the steps below then make it fit.
        if (blob) fits = false;
      } catch {
        // The picture stays as it is, or the steps below make it fit.
      }
    }
    if (fits) return { file };
    let failed = false;
    for (const scale of SCALES) {
      try {
        const blob = await smaller(bitmap, Math.max(1, Math.round(Math.min(MAX_EDGE, longest) * scale)), colorSpace, maxBytes);
        if (blob) return { file: new File([blob], renamed(file.name || "image", blob.type), { type: blob.type }) };
        failed = false;
      } catch {
        failed = true;
      }
    }
    return { problem: failed ? "unreadable" : "too_large" };
  } finally {
    bitmap.close();
  }
}
