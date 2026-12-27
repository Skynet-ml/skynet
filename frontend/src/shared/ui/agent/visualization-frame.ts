/**
 * Helpers for a ```visualize fence: the HTML fragment that the model writes.
 * The chat runs it on the sandbox domain (see usercontent.ts and the repo
 * folder `usercontent/`). This file decides which fences draw, writes the
 * theme's CSS, and builds the standalone page for the download button.
 */

/** The fence language that draws as a visualization. */
export const VISUALIZE_LANG = "visualize";

// A fence this long is not a chart fragment; it shows as code.
const MAX_FRAGMENT = 200_000;

// The fragment goes into the document's body, so a whole page is not a fragment.
const PAGE_TAG = /<(!doctype|html|head|body)\b/i;

// A meta refresh navigates the frame with no script. A fragment has no reason
// to carry one, and the host page removes meta tags anyway.
const HTTP_EQUIV = /http-equiv/i;

// A link or resource hint can make the browser resolve or connect to a host
// that names chat data. No CSP directive stops that, and an
// x-dns-prefetch-control meta tag does not stop a hint that a script adds.
// This text check sees only the fence. A script can build the hint at run
// time, so the sandbox host page also blocks it (blockHints in
// usercontent/host.mjs), on a best-effort basis.
const RESOURCE_HINT = /<link\b|\b(dns-prefetch|preconnect|prefetch|prerender)\b/i;

// The downloaded page: no fetch and no outside scripts, styles, images or
// fonts. It runs the chart's code with none of the sandbox host page's run-time
// guards, so that code can still navigate the page, add a resource hint, or
// use WebRTC from a same-origin child frame.
// It is a local file that the user opens, outside the chat's sandbox domain.
const DOWNLOAD_CSP = [
  "default-src 'none'",
  "script-src 'unsafe-inline'",
  "style-src 'unsafe-inline'",
  "img-src data: blob:",
  "font-src data:",
  "form-action 'none'",
  "base-uri 'none'",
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
export function visualizationStyle(theme: VisualizationTheme): string {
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

// WebRTC reaches STUN and TURN servers on any host, and no CSP directive
// stops it. The page sets the names to undefined before its other scripts,
// in its top window only: a child frame has its own.
const NO_WEBRTC =
  "<script>" +
  '["RTCPeerConnection","webkitRTCPeerConnection","RTCDataChannel","RTCSessionDescription","RTCIceCandidate"]' +
  ".forEach(function(k){try{Object.defineProperty(window,k,{value:undefined,writable:false,configurable:false})}catch(e){}})" +
  "</script>";

/**
 * Build the standalone page that the download button saves.
 *
 * Args:
 *   fragment: The fence's HTML, with its own scripts.
 *   runtime: The chart library scripts (d3, then Observable Plot) as text.
 *   theme: The app's theme.
 *
 * Returns:
 *   The page's HTML.
 */
export function visualizationDownload(
  fragment: string,
  runtime: string[],
  theme: VisualizationTheme,
): string {
  const head = [
    `<meta charset="utf-8">`,
    `<meta http-equiv="Content-Security-Policy" content="${DOWNLOAD_CSP}">`,
    `<meta name="viewport" content="width=device-width,initial-scale=1">`,
    NO_WEBRTC,
    `<style>${visualizationStyle(theme)}</style>`,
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
