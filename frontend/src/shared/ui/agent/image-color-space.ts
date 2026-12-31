/*
 * Which colour space a picture file uses. An iPhone or a Mac screenshot has wide Display P3 colours,
 * and a canvas in plain sRGB makes them dull.
 */

const MAX_IMAGE_METADATA_BYTES = 1024 * 1024;

// D50-adapted Display P3 primaries, as an ICC profile's rXYZ, gXYZ and bXYZ tags carry them.
const DISPLAY_P3_ICC_PRIMARIES = [
  [0x7258595a, 0.5151, 0.2412, -0.0011],
  [0x6758595a, 0.292, 0.6922, 0.0419],
  [0x6258595a, 0.1571, 0.0666, 0.7841],
] as const;

function iccProfileIsDisplayP3(view: DataView, start: number, end: number): boolean {
  if (start + 132 > end) return false;
  const tagCount = Math.min(view.getUint32(start + 128), Math.floor((end - start - 132) / 12));
  let matched = 0;
  for (let index = 0; index < tagCount; index += 1) {
    const entry = start + 132 + index * 12;
    const primary = DISPLAY_P3_ICC_PRIMARIES.find(
      ([signature]) => signature === view.getUint32(entry),
    );
    if (!primary) continue;
    const tag = start + view.getUint32(entry + 4);
    if (tag < start || tag + 20 > end || view.getUint32(tag) !== 0x58595a20) return false;
    for (let axis = 0; axis < 3; axis += 1) {
      if (Math.abs(view.getInt32(tag + 8 + axis * 4) / 65536 - primary[axis + 1]!) > 0.005) {
        return false;
      }
    }
    matched += 1;
  }
  return matched === DISPLAY_P3_ICC_PRIMARIES.length;
}

async function inflateIccProfile(deflated: Uint8Array<ArrayBuffer>): Promise<Uint8Array | null> {
  const reader = new Blob([deflated])
    .stream()
    .pipeThrough(new DecompressionStream("deflate"))
    .getReader();
  const chunks: Uint8Array[] = [];
  let length = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      length += value.length;
      // A real profile is a few KiB; refuse to inflate a compression bomb.
      if (length > MAX_IMAGE_METADATA_BYTES) return null;
      chunks.push(value);
    }
  } catch {
    return null;
  } finally {
    void reader.cancel().catch(() => undefined);
  }
  const profile = new Uint8Array(length);
  let offset = 0;
  for (const chunk of chunks) {
    profile.set(chunk, offset);
    offset += chunk.length;
  }
  return profile;
}

function iccProfileBytesAreDisplayP3(profile: Uint8Array): boolean {
  return iccProfileIsDisplayP3(
    new DataView(profile.buffer, profile.byteOffset, profile.byteLength),
    0,
    profile.byteLength,
  );
}

const PNG_CICP_PRIMARIES = new Set([1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 22]);
const PNG_CICP_TRANSFERS = new Set([1, 4, 5, 6, 7, 8, 11, 13, 14, 15, 16, 17, 18]);

function pngCicpIsSupported(bytes: Uint8Array, data: number): boolean {
  return (
    PNG_CICP_PRIMARIES.has(bytes[data]!) &&
    PNG_CICP_TRANSFERS.has(bytes[data + 1]!) &&
    bytes[data + 2] === 0 &&
    bytes[data + 3] === 1
  );
}

async function pngIsDisplayP3(bytes: Uint8Array<ArrayBuffer>, view: DataView): Promise<boolean> {
  // PNG Third Edition gives a valid pre-PLTE cICP chunk precedence over iCCP regardless of order.
  let sawPlte = false;
  let sawCicp = false;
  let sawIccp = false;
  let iccpRange: readonly [number, number] | null = null;
  for (let offset = 8; offset + 8 <= bytes.length;) {
    const length = view.getUint32(offset);
    const type = view.getUint32(offset + 4);
    const data = offset + 8;
    if (type === 0x49444154 || data + length > bytes.length) break;
    if (type === 0x504c5445) {
      sawPlte = true;
    } else if (type === 0x63494350 && !sawPlte && !sawCicp && length === 4) {
      sawCicp = true;
      if (pngCicpIsSupported(bytes, data)) return bytes[data] === 12;
    } else if (type === 0x69434350 && !sawIccp) {
      sawIccp = true;
      const nameEnd = bytes.subarray(data, data + Math.min(length, 80)).indexOf(0);
      if (nameEnd > 0 && nameEnd + 2 <= length && bytes[data + nameEnd + 1] === 0) {
        iccpRange = [data + nameEnd + 2, data + length];
      }
    }
    offset = data + length + 4;
  }
  if (!iccpRange) return false;
  const profile = await inflateIccProfile(bytes.slice(iccpRange[0], iccpRange[1]));
  return profile !== null && iccProfileBytesAreDisplayP3(profile);
}

const JPEG_ICC_SIGNATURE = "ICC_PROFILE\0";

function jpegIsDisplayP3(bytes: Uint8Array, view: DataView): boolean {
  const segments: Uint8Array[] = [];
  let count = 0;
  let found = 0;
  for (let offset = 2; offset + 2 <= bytes.length && bytes[offset] === 0xff;) {
    const marker = bytes[offset + 1]!;
    if (marker === 0xff) {
      offset += 1;
      continue;
    }
    if (marker === 0xda || marker === 0xd9) break;
    if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) {
      offset += 2;
      continue;
    }
    if (offset + 4 > bytes.length) break;
    const length = view.getUint16(offset + 2);
    const end = offset + 2 + length;
    if (length < 2 || end > bytes.length) break;
    const signature = String.fromCharCode(...bytes.subarray(offset + 4, offset + 16));
    if (marker === 0xe2 && end > offset + 18 && signature === JPEG_ICC_SIGNATURE) {
      // ICC.1 Annex B.4 allows chunks in any order; place each by its 1-based sequence number.
      const sequence = bytes[offset + 16]!;
      const total = bytes[offset + 17]!;
      if (
        sequence >= 1 &&
        sequence <= total &&
        (count === 0 || total === count) &&
        !segments[sequence - 1]
      ) {
        count = total;
        segments[sequence - 1] = bytes.subarray(offset + 18, end);
        found += 1;
        if (found === count) break;
      }
    }
    offset = end;
  }
  if (count === 0 || found < count) return false;
  const profile = new Uint8Array(segments.reduce((total, segment) => total + segment.length, 0));
  let offset = 0;
  for (const segment of segments) {
    profile.set(segment, offset);
    offset += segment.length;
  }
  return iccProfileBytesAreDisplayP3(profile);
}

function webpIsDisplayP3(bytes: Uint8Array, view: DataView): boolean {
  if (view.getUint32(8) !== 0x57454250) return false;
  for (let offset = 12; offset + 8 <= bytes.length;) {
    const type = view.getUint32(offset);
    const length = view.getUint32(offset + 4, true);
    const data = offset + 8;
    if (data + length > bytes.length) return false;
    if (type === 0x49434350) return iccProfileIsDisplayP3(view, data, data + length);
    offset = data + length + (length % 2);
  }
  return false;
}

/** The colour space of a picture's own profile. A canvas in the same space keeps the colours of the picture. */
export async function readImageColorSpace(file: Blob): Promise<PredefinedColorSpace> {
  const bytes = new Uint8Array(await file.slice(0, MAX_IMAGE_METADATA_BYTES).arrayBuffer());
  if (bytes.length < 16) return "srgb";
  const view = new DataView(bytes.buffer);
  const signature = view.getUint32(0);
  let displayP3 = false;
  if (signature === 0x89504e47) displayP3 = await pngIsDisplayP3(bytes, view);
  else if (signature >>> 16 === 0xffd8) displayP3 = jpegIsDisplayP3(bytes, view);
  else if (signature === 0x52494646) displayP3 = webpIsDisplayP3(bytes, view);
  return displayP3 ? "display-p3" : "srgb";
}
