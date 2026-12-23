import { type IncomingMessage, request as httpRequest } from "node:http";
import { request as httpsRequest } from "node:https";
import { BlockList, isIP } from "node:net";

import { checkUrl } from "./agent-browser";

// The site icon of a browser tab. The page chooses the address of its icon, so
// the address and the answer are both untrusted: the app's own window never
// loads the address, it only gets a small checked image as a data URL.
// Only PNG and ICO files pass: their size is at one fixed place, so this check
// and the window's decoder read the same one. An SVG can hang a window, and the
// other formats can hide a large picture or many frames behind a small size.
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
  /**
   * Send one GET without cookies. It rejects when the body is over the limit.
   * With an `address` it connects to that IP address and to no other, else it uses the tab's own session.
   */
  get(url: string, limit: number, signal: AbortSignal, address: string | null): Promise<IconAnswer>;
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

const isSide = (side: number) => side >= 1 && side <= ICON_MAX_PIXELS;
const PNG = Buffer.from("\x89PNG\r\n\x1a\n\0\0\0\rIHDR", "latin1");

/** A still PNG of a small size. An animation can keep the window busy with many frames. */
const isSmallPng = (data: Buffer) => data.subarray(0, PNG.length).equals(PNG) && isSide(data.readUInt32BE(16)) && isSide(data.readUInt32BE(20)) && !data.includes("acTL");

/** A plain bitmap of an ICO file. Its height counts the picture and its mask. */
const isSmallBitmap = (data: Buffer) => data.readUInt32LE(0) === 40 && isSide(data.readInt32LE(4)) && isSide(data.readInt32LE(8) / 2) && data.readUInt32LE(16) === 0;

/** An ICO file. Its directory can lie about a size, so each picture's own header must be right. */
function isSmallIco(data: Buffer): boolean {
  const count = data.readUInt16LE(4);
  if (data.readUInt32LE(0) !== 0x10000 || count === 0) return false;
  for (let index = 0; index < count; index += 1) {
    const picture = data.subarray(data.readUInt32LE(6 + index * 16 + 12));
    if (!isSmallPng(picture) && !isSmallBitmap(picture)) return false;
  }
  return true;
}

/**
 * Make a data URL from the bytes of an icon.
 *
 * The bytes give the type, because the type that a server names can be wrong.
 *
 * Returns:
 *   The data URL, or null when the bytes are not a small PNG or ICO image.
 */
export function iconData(data: Buffer): string | null {
  if (data.length === 0 || data.length > ICON_MAX_BYTES) return null;
  try {
    const type = isSmallPng(data) ? "png" : isSmallIco(data) ? "x-icon" : null;
    return type && `data:image/${type};base64,${data.toString("base64")}`;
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

/**
 * Send one GET to an IP address that is already checked. The host's name server
 * could give another address the second time, so nothing asks it again.
 */
export async function getPinned(raw: string, address: string, limit: number, signal: AbortSignal): Promise<IconAnswer> {
  const url = new URL(raw);
  const found = { address, family: isIP(address) };
  const response = await new Promise<IncomingMessage>((resolve, reject) => {
    const send = url.protocol === "https:" ? httpsRequest : httpRequest;
    // A shared agent could reuse a connection to an older address of the same host.
    send(url, { agent: false, signal, lookup: (_host, options, done) => (options.all ? done(null, [found]) : done(null, found.address, found.family)) }, resolve)
      .on("error", reject)
      .end();
  });
  const status = response.statusCode ?? 0;
  const location = status >= 300 && status < 400 ? (response.headers.location ?? null) : null;
  const chunks: Buffer[] = [];
  let size = 0;
  if (location !== null) response.destroy();
  else
    for await (const chunk of response as AsyncIterable<Buffer>) {
      size += chunk.length;
      // Leaving the loop with an error also closes the connection.
      if (size > limit) throw new Error("The icon is too large.");
      chunks.push(chunk);
    }
  return { status, location, body: Buffer.concat(chunks) };
}

/** Say how the page may get its icon at this address, or null when it may not. Each redirect gets the same check. */
async function wayTo(raw: string, page: string, network: IconNetwork): Promise<{ address: string | null } | null> {
  const origin = originOf(raw);
  if (!origin || "error" in checkUrl(raw, network.blockedOrigins())) return null;
  // The page can read its own server by itself. Another server must be on the public internet.
  if (origin === originOf(page)) return { address: null };
  const host = new URL(raw).hostname.replace(/^\[|\]$/g, "");
  const addresses = isIP(host) ? [host] : await network.resolve(host);
  return addresses[0] && addresses.every(isPublicAddress) ? { address: addresses[0] } : null;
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
      const way = await wayTo(url, page, network);
      if (!way || signal.aborted) return null;
      const answer = await network.get(url, ICON_MAX_BYTES, signal, way.address);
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
