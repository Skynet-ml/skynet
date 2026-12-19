/**
 * The document that draws a ```visualize fence: an HTML fragment that the
 * model wrote, run in a frame with `sandbox="allow-scripts"` and no
 * `allow-same-origin`. Its origin is opaque, so it cannot read the app's
 * cookies, storage or DOM. A content policy blocks every network request:
 * the chart library comes inline with the document, not from a CDN. A guard
 * cancels every navigation of the frame and removes WebRTC. A small hook posts the frame's
 * height, its load and its errors to the parent, with a token that the
 * parent checks.
 */

/** The fence language that draws as a visualization. */
export const VISUALIZE_LANG = "visualize";

/** The `type` of every message the frame posts. */
export const VISUALIZATION_MESSAGE = "skynet-visualization";

/** The frame never grows past this height, as in ChatGPT. */
export const VISUALIZATION_MAX_HEIGHT = 10000;

// A fence this long is not a chart fragment; it shows as code.
const MAX_FRAGMENT = 200_000;

// The fragment goes into the document's body, so a whole page is not a fragment.
const PAGE_TAG = /<(!doctype|html|head|body)\b/i;

// A meta refresh navigates the frame with no script. The guard should cancel
// it too, but a fragment has no reason to carry one.
const HTTP_EQUIV = /http-equiv/i;

// A link or resource hint can make the browser resolve or connect to a host
// that names chat data, which the CSP does not stop in every browser.
const RESOURCE_HINT = /<link\b|\b(dns-prefetch|preconnect|prefetch|prerender)\b/i;

// With no connect-src, fetch, XHR, WebSocket and beacons fail. Scripts and
// styles come only from the document itself, and images only from data and
// blob URLs. A policy cannot stop the frame from navigating itself, and the
// model writes the fragment from the chat, so a prompt injection can put chat
// data in a URL. The navigation guard below cancels those navigations.
// connect-src does not cover WebRTC either, so the guard removes it.
// prefetch-src is not in every browser; where it is not, the fragment check
// above and the dns-prefetch-control meta tag cover resource hints.
//
// Residual risk: the frame runs in the app's own browser and network stack.
// An opaque-origin srcdoc frame with these blocks is not a full network
// boundary. For example, a nested about:blank frame has its own, untouched
// WebRTC objects. The stronger fix is a follow-up: serve the frame from a
// separate origin, or run it in an Electron session that denies all network.
const CSP = [
  "default-src 'none'",
  "script-src 'unsafe-inline'",
  "style-src 'unsafe-inline'",
  "img-src data: blob:",
  "font-src data:",
  "form-action 'none'",
  "base-uri 'none'",
  "prefetch-src 'none'",
].join("; ");

// The six series colours, light then dark, and the base type and corner size.
const SERIES: Array<[string, string]> = [
  ["rgb(51 156 255)", "rgb(131 195 255)"],
  ["rgb(243 136 59)", "rgb(245 154 86)"],
  ["rgb(93 201 119)", "rgb(116 213 139)"],
  ["rgb(235 119 177)", "rgb(240 143 192)"],
  ["rgb(155 121 236)", "rgb(170 145 239)"],
  ["rgb(58 185 177)", "rgb(90 203 194)"],
];

/**
 * Tell whether a closed ```visualize fence holds a fragment the frame can draw.
 *
 * Args:
 *   code: The fence's text.
 *
 * Returns:
 *   False for an empty fence, a very long one, a whole HTML page, or one
 *   with an http-equiv, a link tag or a resource hint; the chat then shows
 *   the text as a code block.
 */
export function isVisualizationFragment(code: string): boolean {
  const text = code.trim();
  return (
    text.length > 0 &&
    text.length <= MAX_FRAGMENT &&
    !PAGE_TAG.test(text) &&
    !HTTP_EQUIV.test(text) &&
    !RESOURCE_HINT.test(text)
  );
}

/**
 * Tell whether a browser window can cancel its frames' navigations.
 *
 * The navigation guard needs the Navigation API (Chromium, so always in the
 * desktop app). Without it a frame could navigate with chat data in the URL,
 * so the chat shows the fence as code instead.
 *
 * Args:
 *   win: The app's window.
 *
 * Returns:
 *   True when the window has the Navigation API.
 */
export function canGuardNavigation(win: unknown): boolean {
  const nav = (win as { navigation?: { addEventListener?: unknown } } | null)?.navigation;
  return typeof nav?.addEventListener === "function";
}

/**
 * Write a value as JSON that is safe inside an inline script.
 *
 * Args:
 *   value: The value to embed.
 *
 * Returns:
 *   JSON with every `<` escaped, so no text can close the script tag.
 */
function scriptJson(value: unknown): string {
  return JSON.stringify(value).replace(/</g, "\\u003c");
}

/** Escape a runtime script so that its text cannot close the script tag early. */
function inlineScript(source: string): string {
  return `<script>${source.replace(/<\/script/gi, "<\\/script")}</script>`;
}

export interface VisualizationTheme {
  dark: boolean;
  /** The app's page background, a CSS colour. */
  background: string;
  /** The app's text colour, a CSS colour. */
  foreground: string;
}

/**
 * Write the frame's style: theme variables with light-dark(), so a fragment
 * that uses them draws in both themes.
 *
 * Args:
 *   theme: The app's theme when the frame loads.
 *
 * Returns:
 *   The CSS text.
 */
function themeStyle(theme: VisualizationTheme): string {
  const series = SERIES.map(
    ([light, dark], i) => `--series-${i + 1}:light-dark(${light},${dark});`,
  ).join("");
  return (
    `:root{color-scheme:${theme.dark ? "dark" : "light"};${series}` +
    `--background:${theme.background};--foreground:${theme.foreground};` +
    "--font-size:14px;--radius:8px;" +
    "--font-sans:ui-sans-serif,system-ui,-apple-system,'Segoe UI',sans-serif}" +
    "html,body{margin:0;background:transparent;color:var(--foreground);font:var(--font-size)/1.5 var(--font-sans)}" +
    // flow-root keeps the fragment's margins inside the body, so the measured height includes them.
    // relative makes the body hold absolute content, so its scrollHeight counts it.
    "body{display:flow-root;position:relative}svg{max-width:100%;height:auto}"
  );
}

// WebRTC reaches STUN and TURN servers on any host, and connect-src does not
// stop it.
const WEBRTC = [
  "RTCPeerConnection",
  "webkitRTCPeerConnection",
  "RTCDataChannel",
  "RTCSessionDescription",
];

// The first script of the page, before the hook, the chart library and the
// fragment. It cancels every navigation that the page starts; the fragment
// cannot remove a listener it has no reference to. It sets the WebRTC names
// to undefined, read-only and not configurable, so no later script can put
// them back.
const GUARD =
  "<script>(function(){" +
  'var n=window.navigation;if(n)n.addEventListener("navigate",function(e){e.preventDefault()});' +
  `${JSON.stringify(WEBRTC)}.forEach(function(k){` +
  "Object.defineProperty(window,k,{value:undefined,writable:false,configurable:false})});" +
  "})()</script>";

/**
 * The hook runs before the fragment. It keeps `parent` and the token in its
 * closure and removes its own script tag, so the fragment does not find the
 * token in the page. It posts the body's height whenever it changes, a ready
 * message after the load, and every uncaught error.
 */
function hook(token: string): string {
  const t = scriptJson(token);
  const type = scriptJson(VISUALIZATION_MESSAGE);
  return (
    `<script>(function(){"use strict";var P=parent,T=${t},S=document.currentScript;if(S)S.remove();` +
    // An object literal, not assignments, so a setter the fragment adds to
    // Object.prototype cannot read the token.
    `function post(k,h,m){P.postMessage({type:${type},token:T,kind:k,height:h,message:m},"*")}` +
    `function err(m){post("error",0,m==null?"":String(m).slice(0,2000))}` +
    `addEventListener("error",function(e){err(e.message||e.error)});` +
    `addEventListener("unhandledrejection",function(e){err(e.reason&&e.reason.message||e.reason)});` +
    // Content sized in vh grows with the frame, and the frame grows with the
    // content. When the height runs ahead of the frame by the same amount
    // three times in a row, that loop is running, so the hook stops there.
    `var last=-1,gap=null,runs=0;function size(){var b=document.body;if(!b)return;` +
    `var h=Math.ceil(Math.max(b.scrollHeight,b.getBoundingClientRect().height));if(h===last)return;` +
    `var g=h-innerHeight;if(h>last&&g>0&&g===gap){if(++runs>=3)return}else runs=0;` +
    `gap=g;last=h;post("height",h,"")}` +
    `addEventListener("load",function(e){if(!e.isTrusted)return;size();` +
    `new ResizeObserver(size).observe(document.body);post("ready",0,"")});})()</script>`
  );
}

/**
 * Build the frame's document for a fragment.
 *
 * Args:
 *   fragment: The fence's HTML, with its own scripts.
 *   runtime: The chart library scripts (d3, then Observable Plot) as text.
 *   theme: The app's theme when the frame loads.
 *   token: A random value the frame echoes in its messages. Null builds a
 *     standalone page for a download, with no hook.
 *
 * Returns:
 *   The `srcdoc` for the frame, or the downloaded page.
 */
export function visualizationDocument(
  fragment: string,
  runtime: string[],
  theme: VisualizationTheme,
  token: string | null,
): string {
  const head = [
    `<meta charset="utf-8">`,
    `<meta http-equiv="Content-Security-Policy" content="${CSP}">`,
    `<meta http-equiv="x-dns-prefetch-control" content="off">`,
    `<meta name="viewport" content="width=device-width,initial-scale=1">`,
    GUARD,
    `<style>${themeStyle(theme)}</style>`,
    token === null ? "" : hook(token),
    ...runtime.map(inlineScript),
  ].join("");
  return `<!doctype html><html><head>${head}</head><body>${fragment}</body></html>`;
}

/** The most error text that "Ask to fix it" puts into the user's message. */
export const FIX_ERROR_MAX = 300;

// Control and line characters, and the bidi controls that can make text read
// in another order than it runs.
const UNSAFE_CHARS =
  /[\u0000-\u001f\u007f-\u009f\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]/g;

/**
 * Make a frame's error text safe to quote in the user's fix request.
 *
 * The fragment writes this text, so it is untrusted: it must stay one short
 * quoted line that cannot end its quotes or look like more of the message.
 *
 * Args:
 *   text: The error text the frame sent.
 *
 * Returns:
 *   One line of at most FIX_ERROR_MAX code points, with no control characters
 *   and no double quotes or backticks.
 */
export function quotableError(text: string): string {
  const line = text
    .replace(UNSAFE_CHARS, " ")
    .replace(/["`\u201c\u201d]/g, "'")
    .replace(/\s+/g, " ")
    .trim();
  // Cut on code points, so the cut never splits a surrogate pair.
  const points = Array.from(line);
  return points.length > FIX_ERROR_MAX ? `${points.slice(0, FIX_ERROR_MAX - 1).join("")}…` : line;
}

export type VisualizationMessage =
  | { kind: "ready" }
  | { kind: "height"; height: number }
  | { kind: "error"; message: string };

/**
 * Read a message event as one from this visualization's frame.
 *
 * Args:
 *   event: The message event's source window and data.
 *   frame: The frame's own window; a message from any other window is dropped.
 *   token: The token the frame's document was built with.
 *
 * Returns:
 *   The message, with the height capped, or null when it is not this frame's.
 */
export function readVisualizationMessage(
  event: { source: unknown; data: unknown },
  frame: unknown,
  token: string,
): VisualizationMessage | null {
  if (frame == null || event.source !== frame) return null;
  const d = event.data as {
    type?: unknown;
    token?: unknown;
    kind?: unknown;
    height?: unknown;
    message?: unknown;
  };
  if (!d || typeof d !== "object" || d.type !== VISUALIZATION_MESSAGE || d.token !== token)
    return null;
  if (d.kind === "ready") return { kind: "ready" };
  if (d.kind === "height" && typeof d.height === "number" && Number.isFinite(d.height))
    return {
      kind: "height",
      height: Math.min(VISUALIZATION_MAX_HEIGHT, Math.max(0, Math.ceil(d.height))),
    };
  if (d.kind === "error" && typeof d.message === "string")
    return { kind: "error", message: d.message };
  return null;
}
