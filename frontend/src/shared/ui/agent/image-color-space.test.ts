import assert from "node:assert/strict";
import { test } from "node:test";
import { deflateSync } from "node:zlib";

import { readImageColorSpace } from "./image-color-space.ts";

const pngSignature = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
const encoder = new TextEncoder();

function iccProfile(
  primaries: ReadonlyArray<readonly [number, number, number, number]>,
): Uint8Array<ArrayBuffer> {
  const profile = new DataView(new ArrayBuffer(132 + primaries.length * 32));
  profile.setUint32(128, primaries.length);
  primaries.forEach(([signature, ...xyz], index) => {
    const tag = 132 + primaries.length * 12 + index * 20;
    profile.setUint32(132 + index * 12, signature);
    profile.setUint32(136 + index * 12, tag);
    profile.setUint32(140 + index * 12, 20);
    profile.setUint32(tag, 0x58595a20);
    xyz.forEach((value, axis) => profile.setInt32(tag + 8 + axis * 4, Math.round(value * 65536)));
  });
  return new Uint8Array(profile.buffer);
}

const displayP3Profile = iccProfile([
  [0x7258595a, 0.5151, 0.2412, -0.0011],
  [0x6758595a, 0.292, 0.6922, 0.0419],
  [0x6258595a, 0.1571, 0.0666, 0.7841],
]);
const srgbProfile = iccProfile([
  [0x7258595a, 0.4361, 0.2225, 0.0139],
  [0x6758595a, 0.3851, 0.7169, 0.0971],
  [0x6258595a, 0.1431, 0.0606, 0.7141],
]);

function pngChunk(type: string, data: Uint8Array): Uint8Array<ArrayBuffer> {
  const chunk = new Uint8Array(12 + data.length);
  new DataView(chunk.buffer).setUint32(0, data.length);
  chunk.set(encoder.encode(type), 4);
  chunk.set(data, 8);
  return chunk;
}

function iccpChunk(name: string, profile: Uint8Array): Uint8Array<ArrayBuffer> {
  const nameBytes = encoder.encode(name);
  const compressed = deflateSync(profile);
  const data = new Uint8Array(nameBytes.length + 2 + compressed.length);
  data.set(nameBytes, 0);
  data[nameBytes.length] = 0;
  data[nameBytes.length + 1] = 0;
  data.set(compressed, nameBytes.length + 2);
  return pngChunk("iCCP", data);
}

const cicp = (...bytes: number[]) => pngChunk("cICP", new Uint8Array(bytes));
const idat = () => pngChunk("IDAT", new Uint8Array([0]));
const pngFrom = (...chunks: Uint8Array<ArrayBuffer>[]) =>
  new Blob([new Uint8Array(pngSignature), ...chunks, idat()]);


void test("a PNG gives the colour space of its profile", async () => {
  const p3 = iccpChunk("Display P3", displayP3Profile);
  const srgb = iccpChunk("sRGB", srgbProfile);
  assert.equal(await readImageColorSpace(pngFrom(p3)), "display-p3");
  assert.equal(await readImageColorSpace(pngFrom(srgb)), "srgb");
  assert.equal(await readImageColorSpace(pngFrom()), "srgb");
  assert.equal(await readImageColorSpace(pngFrom(srgb, cicp(12, 13, 0, 1))), "display-p3");
  assert.equal(await readImageColorSpace(pngFrom(p3, cicp(1, 13, 0, 1))), "srgb");
  assert.equal(await readImageColorSpace(pngFrom(cicp(1, 13, 0, 0), p3)), "display-p3");
});

void test("a JPEG and a WebP give the colour space of their profile", async () => {
  const jpeg = (profile: Uint8Array) => {
    const head = new Uint8Array([0xff, 0xd8, 0xff, 0xe2, 0, 0, ...encoder.encode("ICC_PROFILE\0"), 1, 1]);
    new DataView(head.buffer).setUint16(4, 16 + profile.length);
    return new Blob([head, new Uint8Array(profile), new Uint8Array([0xff, 0xda])]);
  };
  const webp = (profile: Uint8Array) => {
    const head = new Uint8Array(20);
    head.set(encoder.encode("RIFF"), 0);
    head.set(encoder.encode("WEBPICCP"), 8);
    new DataView(head.buffer).setUint32(16, profile.length, true);
    return new Blob([head, new Uint8Array(profile)]);
  };
  for (const file of [jpeg, webp]) {
    assert.equal(await readImageColorSpace(file(displayP3Profile)), "display-p3");
    assert.equal(await readImageColorSpace(file(srgbProfile)), "srgb");
  }
});

void test("a broken file is sRGB", async () => {
  assert.equal(await readImageColorSpace(new Blob(["x"])), "srgb");
  assert.equal(await readImageColorSpace(pngFrom(pngChunk("iCCP", new Uint8Array([65, 0, 0, 1, 2, 3])))), "srgb");
});
