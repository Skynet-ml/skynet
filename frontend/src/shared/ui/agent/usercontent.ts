/**
 * The app's side of the chart sandbox (SKY-1337).
 *
 * A chart runs on a separate registrable domain, with one subdomain per
 * conversation, so model code never shares an origin, cookies or storage with
 * the app or with another conversation. The host page there (repo folder
 * `usercontent/`) says hello when it loads. The app checks the hello's origin,
 * hands the page one end of a MessageChannel, and sends `runUserCode` over it.
 * Every reply comes back over the same channel.
 */

/** The message that hands the host page its channel. Same value as in usercontent/host.mjs. */
export const USERCONTENT_CONNECT = "skynet-usercontent-connect";

/** The host page's ready message. Same value as in usercontent/host.mjs. */
export const USERCONTENT_HELLO = "skynet-usercontent-hello";

/** The message that the desktop preload forwards to the main process. */
export const USERCONTENT_BRIDGE = "skynet-usercontent-bridge";

// The local server (node usercontent/serve.mjs). Chromium resolves every
// *.localhost name to the loopback address.
const DEV_BASE = "http://localhost:3100";

// A constant prefix, so the host name is not a plain hash of the id.
const HOST_PREFIX = "skynet-usercontent:";

/**
 * Read the sandbox base URL for this build.
 *
 * Returns:
 *   NEXT_PUBLIC_USERCONTENT_BASE, for example https://staging.skynetusercontent.com,
 *   or the local server's URL.
 */
export function usercontentBase(): string {
  return process.env.NEXT_PUBLIC_USERCONTENT_BASE || DEV_BASE;
}

/**
 * Build a conversation's sandbox URL.
 *
 * Args:
 *   conversationId: The conversation's id.
 *   base: The sandbox base URL.
 *
 * Returns:
 *   `https://<hash>.<base host>/`: the hash is the first 32 hex digits of a
 *   SHA-256 of the id, so the host name holds no user data.
 */
export async function usercontentUrl(
  conversationId: string,
  base = usercontentBase(),
): Promise<string> {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(HOST_PREFIX + conversationId),
  );
  const hex = Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
  const url = new URL(base);
  return `${url.protocol}//${hex.slice(0, 32)}.${url.host}/`;
}

/** What model code may load: nothing from the network, by default. */
export interface UsercontentCsp {
  disableNetworkRequests: boolean;
  connectDomains: string[];
  resourceDomains: string[];
}

/** Charts bring their libraries with them, so they need no network at all. */
export const CHART_CSP: UsercontentCsp = {
  disableNetworkRequests: true,
  connectDomains: [],
  resourceDomains: [],
};

/** The one call the app makes on the host page. */
export interface RunUserCode {
  type: "runUserCode";
  id: string;
  /** The model's HTML fragment. */
  code: string;
  /** Library scripts as text, run before the fragment's scripts. */
  libraries: string[];
  /** The theme's CSS. */
  style: string;
  csp: UsercontentCsp;
}

/**
 * Tell whether a window message is the hello of this chart's host page.
 *
 * Args:
 *   event: The message event's source, origin and data.
 *   frame: The chart frame's window.
 *   origin: The sandbox origin the frame loaded.
 *
 * Returns:
 *   True only for a hello from that window and that exact origin.
 */
export function isUsercontentHello(
  event: { source: unknown; origin: string; data: unknown },
  frame: unknown,
  origin: string,
): boolean {
  const data = event.data as { type?: unknown } | null;
  return (
    frame != null &&
    event.source === frame &&
    event.origin === origin &&
    typeof data === "object" &&
    data !== null &&
    data.type === USERCONTENT_HELLO
  );
}

export type UsercontentMessage =
  | { type: "ready" }
  | { type: "height"; height: number }
  | { type: "error"; message: string }
  | { type: "violation"; origin: string };

/** The frame never grows past this height, as in ChatGPT. */
export const USERCONTENT_MAX_HEIGHT = 10000;

/**
 * Read a message from the host page's channel.
 *
 * The host page forwards what model code sends, so every value is untrusted:
 * the height is capped, and text only ever shows as text.
 *
 * Args:
 *   data: The message data.
 *   id: The current run's id; a message for an older run is dropped.
 *
 * Returns:
 *   The message, or null.
 */
export function readUsercontentMessage(data: unknown, id: string): UsercontentMessage | null {
  const d = data as {
    type?: unknown;
    id?: unknown;
    height?: unknown;
    message?: unknown;
    origin?: unknown;
  } | null;
  if (!d || typeof d !== "object" || d.id !== id) return null;
  if (d.type === "ready") return { type: "ready" };
  if (d.type === "height" && typeof d.height === "number" && Number.isFinite(d.height))
    return {
      type: "height",
      height: Math.min(USERCONTENT_MAX_HEIGHT, Math.max(0, Math.ceil(d.height))),
    };
  if (d.type === "error" && typeof d.message === "string")
    return { type: "error", message: d.message.slice(0, 2000) };
  if (d.type === "violation" && typeof d.origin === "string") {
    try {
      const url = new URL(d.origin);
      if (/^(https?|wss?):$/.test(url.protocol)) return { type: "violation", origin: url.origin };
    } catch {
      return null;
    }
  }
  return null;
}

/**
 * Tell whether the desktop app shows charts in a webview of their own.
 *
 * Args:
 *   win: The app's window.
 *
 * Returns:
 *   True when the desktop preload offers the webview bridge.
 */
export function hasUsercontentWebview(win: unknown): boolean {
  const desktop = (win as { skynetDesktop?: { usercontentWebview?: unknown } } | null)
    ?.skynetDesktop;
  return desktop?.usercontentWebview === true;
}
