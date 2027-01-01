/**
 * What the browser gives only to a secure page, for a page on a plain `http://` network address.
 *
 * A paired browser on the same network opens such an address. There `crypto.randomUUID`, `crypto.subtle`
 * and the clipboard do not exist, and the chats use all three.
 */

const ROUND_KEYS = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

const rotate = (value: number, bits: number) => (value << bits) | (value >>> (32 - bits));

/** The bytes in blocks of 64, with the end mark and the length that SHA-1 and SHA-256 add. */
function blocksOf(data: Uint8Array): DataView {
  const padded = new Uint8Array(((data.length + 72) >> 6) << 6);
  padded.set(data);
  padded[data.length] = 0x80;
  const view = new DataView(padded.buffer);
  view.setUint32(padded.length - 8, Math.floor(data.length / 0x20000000));
  view.setUint32(padded.length - 4, data.length << 3);
  return view;
}

/** The words of a hash as its bytes. */
function bytesOf(hash: Uint32Array): ArrayBuffer {
  const out = new DataView(new ArrayBuffer(hash.length * 4));
  hash.forEach((value, i) => out.setUint32(i * 4, value));
  return out.buffer;
}

/** The SHA-1 of some bytes. GitHub's links name a file with it; no secret depends on it. */
export function sha1(data: Uint8Array): ArrayBuffer {
  const view = blocksOf(data);
  const hash = new Uint32Array([0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476, 0xc3d2e1f0]);
  const words = new Uint32Array(80);
  for (let block = 0; block < view.byteLength; block += 64) {
    for (let i = 0; i < 80; i += 1)
      words[i] =
        i < 16
          ? view.getUint32(block + i * 4)
          : rotate(words[i - 3]! ^ words[i - 8]! ^ words[i - 14]! ^ words[i - 16]!, 1);
    let [a, b, c, d, e] = hash as unknown as [number, number, number, number, number];
    for (let i = 0; i < 80; i += 1) {
      const mix =
        i < 20
          ? ((b & c) | (~b & d)) + 0x5a827999
          : i < 40
            ? (b ^ c ^ d) + 0x6ed9eba1
            : i < 60
              ? ((b & c) | (b & d) | (c & d)) + 0x8f1bbcdc
              : (b ^ c ^ d) + 0xca62c1d6;
      [a, b, c, d, e] = [(rotate(a, 5) + mix + e + words[i]!) | 0, a, rotate(b, 30), c, d];
    }
    [a, b, c, d, e].forEach((value, i) => {
      hash[i]! += value;
    });
  }
  return bytesOf(hash);
}

/** The SHA-256 of some bytes. It names content; no secret depends on it. */
export function sha256(data: Uint8Array): ArrayBuffer {
  const view = blocksOf(data);
  const hash = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ]);
  const words = new Uint32Array(64);
  const turn = (value: number, bits: number) => (value >>> bits) | (value << (32 - bits));
  for (let block = 0; block < view.byteLength; block += 64) {
    for (let i = 0; i < 64; i += 1) {
      if (i < 16) {
        words[i] = view.getUint32(block + i * 4);
        continue;
      }
      const near = words[i - 2]!;
      const far = words[i - 15]!;
      words[i] =
        words[i - 16]! +
        (turn(far, 7) ^ turn(far, 18) ^ (far >>> 3)) +
        words[i - 7]! +
        (turn(near, 17) ^ turn(near, 19) ^ (near >>> 10));
    }
    let [a, b, c, d, e, f, g, h] = hash as unknown as [
      number, number, number, number, number, number, number, number,
    ];
    for (let i = 0; i < 64; i += 1) {
      const first =
        h + (turn(e, 6) ^ turn(e, 11) ^ turn(e, 25)) + ((e & f) ^ (~e & g)) + ROUND_KEYS[i]! + words[i]!;
      const second = (turn(a, 2) ^ turn(a, 13) ^ turn(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
      [h, g, f, e, d, c, b, a] = [g, f, e, (d + first) | 0, c, b, a, (first + second) | 0];
    }
    [a, b, c, d, e, f, g, h].forEach((value, i) => {
      hash[i]! += value;
    });
  }
  return bytesOf(hash);
}

/** A random version 4 UUID. */
export function randomUuid(): `${string}-${string}-${string}-${string}-${string}` {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6]! & 15) | 64;
  bytes[8] = (bytes[8]! & 63) | 128;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** Copy text with the command that also works without a secure page. */
async function writeText(text: string): Promise<void> {
  const focused = document.activeElement;
  const field = document.createElement("textarea");
  field.value = text;
  field.style.position = "fixed";
  field.style.opacity = "0";
  // An open dialog pulls the focus back from a field outside it.
  (focused?.closest("[role=dialog]") ?? document.body).append(field);
  field.select();
  const copied = document.execCommand("copy");
  field.remove();
  if (focused instanceof HTMLElement) focused.focus();
  if (!copied) throw new Error("The browser did not copy the text.");
}

/** Add what is missing. A secure page has everything and stays as it is. */
export function completeInsecurePage(): void {
  if (window.isSecureContext) return;
  const add = (target: object, name: string, value: unknown) => {
    if (!(name in target) || (target as Record<string, unknown>)[name] === undefined)
      Object.defineProperty(target, name, { value, configurable: true });
  };
  add(crypto, "randomUUID", randomUuid);
  add(crypto, "subtle", {
    digest: async (algorithm: string, data: Uint8Array) => {
      if (algorithm === "SHA-256") return sha256(data);
      if (algorithm === "SHA-1") return sha1(data);
      throw new Error(`This page has no ${algorithm}.`);
    },
  });
  add(navigator, "clipboard", { writeText });
}
