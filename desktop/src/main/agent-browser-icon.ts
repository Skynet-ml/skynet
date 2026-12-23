import { BlockList, isIP } from "node:net";

import { checkUrl } from "./agent-browser";

// The site icon of a browser tab. The page chooses the address of its icon, so
// the address and the answer are both untrusted: the app's own window never
// loads the address, it only gets a small checked image as a data URL.
// This file does not import Electron, so the tests run it with a fake network.

export const ICON_MAX_BYTES = 128 * 1024;
/** A small file can hold a huge picture, so the size in pixels has a limit too. */
export const ICON_MAX_PIXELS = 1024;
const MAX_REDIRECTS = 3;
const MAX_OFFERED = 4;
const TIMEOUT_MS = 5_000;

export interface IconAnswer {
  status: number;
  /** The address of a redirect, which the network does not follow by itself. */
  location: string | null;
  body: Buffer;
}

export interface IconNetwork {
  /** Send one GET without cookies in the tab's own session. It rejects when the body is over the limit. */
  get(url: string, limit: number, signal: AbortSignal): Promise<IconAnswer>;
  /** The IP addresses of a host name. */
  resolve(host: string): Promise<string[]>;
  /** The app's own origins, which the browser does not open. */
  blockedOrigins(): readonly string[];
}

const LOCAL = new BlockList();
for (const [net, prefix] of [["0.0.0.0", 8], ["10.0.0.0", 8], ["100.64.0.0", 10], ["127.0.0.0", 8], ["169.254.0.0", 16], ["172.16.0.0", 12], ["192.168.0.0", 16], ["224.0.0.0", 3]] as const) LOCAL.addSubnet(net, prefix, "ipv4");
for (const [net, prefix] of [["::", 128], ["::1", 128], ["64:ff9b::", 96], ["fc00::", 7], ["fe80::", 10], ["ff00::", 8]] as const) LOCAL.addSubnet(net, prefix, "ipv6");

/** Say if an IP address is on the public internet, not this machine or its network. */
export function isPublicAddress(address: string): boolean {
  const kind = isIP(address);
  return kind !== 0 && !LOCAL.check(address, kind === 6 ? "ipv6" : "ipv4");
}

function originOf(raw: string): string | null {
  const url = URL.parse(raw);
  return url && /^https?:$/.test(url.protocol) ? url.origin : null;
}

type Pixels = readonly [width: number, height: number];

function jpegPixels(data: Buffer): Pixels | null {
  let at = 2;
  while (at + 9 <= data.length && data[at] === 0xff) {
    const marker = data[at + 1] as number;
    if (marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker)) return [data.readUInt16BE(at + 7), data.readUInt16BE(at + 5)];
    at += 2 + data.readUInt16BE(at + 2);
  }
  return null;
}

function webpPixels(data: Buffer): Pixels | null {
  const chunk = data.toString("latin1", 12, 16);
  if (chunk === "VP8X") return [data.readUIntLE(24, 3) + 1, data.readUIntLE(27, 3) + 1];
  if (chunk === "VP8 ") return [data.readUInt16LE(26) & 0x3fff, data.readUInt16LE(28) & 0x3fff];
  if (chunk !== "VP8L") return null;
  const bits = data.readUInt32LE(21);
  return [(bits & 0x3fff) + 1, ((bits >>> 14) & 0x3fff) + 1];
}

/** The largest picture of an ICO file; its directory can lie, so read each picture's own header. */
function icoPixels(data: Buffer): Pixels | null {
  const count = data.readUInt16LE(4);
  let width = 0;
  let height = 0;
  for (let index = 0; index < count; index += 1) {
    const picture = data.subarray(data.readUInt32LE(6 + index * 16 + 12));
    const png = picture.subarray(0, 4).equals(PNG);
    // The height of a bitmap in an ICO file counts the picture and its mask.
    width = Math.max(width, png ? picture.readUInt32BE(16) : Math.abs(picture.readInt32LE(4)));
    height = Math.max(height, png ? picture.readUInt32BE(20) : Math.abs(picture.readInt32LE(8)) / 2);
  }
  return count ? [width, height] : null;
}

const PNG = Buffer.from([0x89, 0x50, 0x4e, 0x47]);

function readImage(data: Buffer): { type: string; pixels: Pixels | null } | null {
  const head = data.toString("latin1", 0, 12);
  if (data.subarray(0, 4).equals(PNG)) return { type: "image/png", pixels: [data.readUInt32BE(16), data.readUInt32BE(20)] };
  if (/^GIF8[79]a/.test(head)) return { type: "image/gif", pixels: [data.readUInt16LE(6), data.readUInt16LE(8)] };
  if (head.startsWith("\xff\xd8\xff")) return { type: "image/jpeg", pixels: jpegPixels(data) };
  if (/^RIFF[^]{4}WEBP/.test(head)) return { type: "image/webp", pixels: webpPixels(data) };
  if (head.startsWith("\0\0\x01\0")) return { type: "image/x-icon", pixels: icoPixels(data) };
  const markup = data.toString("utf8");
  // An SVG has no pixels of its own. The window shows it only as an image, where its scripts and links do not run.
  if (/^\uFEFF?\s*(<\?xml[^>]*>\s*)?(<!--[^]*?-->\s*|<!DOCTYPE svg[^>[]*>\s*)*<svg[\s>]/i.test(markup)) return { type: "image/svg+xml", pixels: [1, 1] };
  return null;
}

/**
 * Make a data URL from the bytes of an icon.
 *
 * The bytes give the type, because the type that a server names can be wrong.
 *
 * Returns:
 *   The data URL, or null when the bytes are not a small image of a known type.
 */
export function iconData(data: Buffer): string | null {
  if (data.length === 0 || data.length > ICON_MAX_BYTES) return null;
  try {
    const image = readImage(data);
    if (!image?.pixels || image.pixels.some((side) => side < 1 || side > ICON_MAX_PIXELS)) return null;
    return `data:${image.type};base64,${data.toString("base64")}`;
  } catch {
    // A header that ends too early: the file is not a usable image.
    return null;
  }
}

function inlineIcon(raw: string): string | null {
  const comma = raw.indexOf(",");
  if (comma < 0 || raw.length > ICON_MAX_BYTES * 3) return null;
  const body = raw.slice(comma + 1);
  try {
    return iconData(/;\s*base64\s*$/i.test(raw.slice(0, comma)) ? Buffer.from(decodeURIComponent(body), "base64") : Buffer.from(decodeURIComponent(body)));
  } catch {
    return null;
  }
}

/** Say if the page may have its icon at this address: each redirect gets the same check. */
async function mayFetch(raw: string, page: string, network: IconNetwork): Promise<boolean> {
  const origin = originOf(raw);
  if (!origin || "error" in checkUrl(raw, network.blockedOrigins())) return false;
  // The page's own server already has this visitor. Another server must be on the public internet.
  if (origin === originOf(page)) return true;
  const host = new URL(raw).hostname.replace(/^\[|\]$/g, "");
  const addresses = isIP(host) ? [host] : await network.resolve(host);
  return addresses.length > 0 && addresses.every(isPublicAddress);
}

/**
 * Get one icon of a page as a data URL.
 *
 * Args:
 *   raw: The address that the page gives.
 *   page: The address of the page.
 *   network: The tab's own session.
 *   signal: Stops the work when the page goes away.
 *
 * Returns:
 *   The data URL, or null when the address or its answer breaks a rule.
 */
export async function fetchIcon(raw: string, page: string, network: IconNetwork, signal: AbortSignal): Promise<string | null> {
  if (/^data:/i.test(raw)) return inlineIcon(raw);
  let url = raw;
  try {
    for (let hop = 0; hop <= MAX_REDIRECTS; hop += 1) {
      if (!(await mayFetch(url, page, network)) || signal.aborted) return null;
      const answer = await network.get(url, ICON_MAX_BYTES, signal);
      if (answer.location === null) return answer.status >= 200 && answer.status < 300 ? iconData(answer.body) : null;
      url = new URL(answer.location, url).href;
    }
  } catch {
    // The network failed, the time ended or the redirect has no valid address: the page has no icon here.
  }
  return null;
}

/** The icon of one tab, which always belongs to the site that the tab shows. */
export class TabIcon {
  private page = "";
  private data: string | null = null;
  private work: AbortController | null = null;

  constructor(
    private readonly network: IconNetwork,
    private readonly onChange: () => void,
  ) {}

  /** The icon for the address that the tab shows now. A tab on its way to another site has none. */
  of(url: string): string | null {
    return this.data && originOf(url) === originOf(this.page) ? this.data : null;
  }

  /** The tab has a new document. Pages of one site keep the icon until the new page gives its own. */
  navigated(url: string): void {
    this.stop();
    if (originOf(url) !== originOf(this.page)) this.data = null;
    this.page = url;
  }

  /** The page did not load, so no site stands behind the tab. */
  failed(): void {
    this.stop();
    this.page = "";
    this.data = null;
  }

  /** The page gives the addresses of its icons, at the start or later. */
  offered(urls: readonly string[]): void {
    void this.load(urls.slice(0, MAX_OFFERED));
  }

  /** The load ended. A page that gives no address can still have an icon at the usual place. */
  loaded(): void {
    if (!this.work) void this.load([]);
  }

  stop(): void {
    this.work?.abort();
    this.work = null;
  }

  private async load(urls: readonly string[]): Promise<void> {
    const page = this.page;
    const origin = originOf(page);
    if (!origin) return;
    this.stop();
    const work = new AbortController();
    this.work = work;
    let data: string | null = null;
    for (const url of new Set([...urls, `${origin}/favicon.ico`])) {
      data = await fetchIcon(url, page, this.network, AbortSignal.any([work.signal, AbortSignal.timeout(TIMEOUT_MS)]));
      // A newer page or a newer icon took over: this answer is late.
      if (work.signal.aborted) return;
      if (data) break;
    }
    if (data === this.data) return;
    this.data = data;
    this.onChange();
  }
}
