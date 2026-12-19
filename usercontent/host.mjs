/**
 * The sandbox host page of the chat's visualizations (SKY-1337).
 *
 * The app frames this page from a separate registrable domain, one subdomain
 * per conversation. The app sends the model's code once, over a
 * MessageChannel. The page then builds an inner document for that code, in a
 * frame with `sandbox="allow-scripts"` and a strict content policy:
 *
 * - The policy allows one inline script: the bootstrap below, by its hash.
 *   The bootstrap removes WebRTC, then runs the code with eval. A script
 *   that the code adds to the page later (a nested frame's inline script,
 *   an onerror attribute) does not match the hash and does not run, because
 *   a srcdoc or about:blank frame inherits the policy.
 * - The inner frame has no allow-same-origin, so its origin is opaque. Code
 *   in it cannot reach this page or a nested frame and take a fresh
 *   RTCPeerConnection from that window: the browser refuses the access.
 * - Network is off unless the app lists domains.
 *
 * The page forwards the inner frame's height, errors and blocked requests to
 * the app over the same channel.
 */

/** The message that gives this page its channel to the app. */
export const CONNECT = "skynet-usercontent-connect";

/** The message that tells the app this page is ready for its channel. */
export const HELLO = "skynet-usercontent-hello";

/** The `type` of every message that the inner document posts to this page. */
export const INNER = "skynet-usercontent-inner";

/** The frame never grows past this height. */
export const MAX_HEIGHT = 10000;

// WebRTC reaches STUN and TURN servers on any host, and no CSP directive
// stops it (Chromium ignores `webrtc`, and connect-src does not cover it).
export const WEBRTC_NAMES = [
  "RTCPeerConnection",
  "webkitRTCPeerConnection",
  "RTCDataChannel",
  "RTCSessionDescription",
  "RTCIceCandidate",
];

/**
 * The only inline script that the inner document runs. Its hash is in the
 * inner policy, so this exact text must not change at run time.
 *
 * It sets the WebRTC names to undefined, read-only and not configurable, so
 * no later code can put them back. It cancels the frame's own navigations
 * where the Navigation API exists, because a policy cannot stop a frame from
 * navigating itself with chat data in the URL. It then reads the code blocks
 * from the JSON in `#skynet-code` and runs them in order: text with eval, a
 * listed URL as a script element. The `parent` and `post` names stay in its
 * closure, but the code can still post its own messages, so this page and the
 * app treat every message as untrusted.
 */
export const BOOTSTRAP =
  '(function(){"use strict";var P=parent,W=window;' +
  `${JSON.stringify(WEBRTC_NAMES)}.forEach(function(k){try{Object.defineProperty(W,k,{value:undefined,writable:false,configurable:false})}catch(e){}});` +
  'var n=W.navigation;if(n)n.addEventListener("navigate",function(e){e.preventDefault()});' +
  // An object literal, not assignments, so a setter on Object.prototype sees nothing.
  `function post(k,h,m,d){P.postMessage({type:${JSON.stringify(INNER)},kind:k,height:h,message:m,directive:d},"*")}` +
  'function err(m){post("error",0,m==null?"":String(m).slice(0,2000),"")}' +
  'addEventListener("error",function(e){err(e.message||e.error)});' +
  'addEventListener("unhandledrejection",function(e){err(e.reason&&e.reason.message||e.reason)});' +
  'addEventListener("securitypolicyviolation",function(e){post("violation",0,String(e.blockedURI||""),String(e.effectiveDirective||""))});' +
  // Content sized in vh grows with the frame, and the frame grows with the
  // content. Three equal steps past the frame mean that loop, so it stops.
  "var last=-1,gap=null,runs=0;function size(){var b=document.body;if(!b)return;" +
  "var h=Math.ceil(Math.max(b.scrollHeight,b.getBoundingClientRect().height));if(h===last)return;" +
  "var g=h-innerHeight;if(h>last&&g>0&&g===gap){if(++runs>=3)return}else runs=0;" +
  'gap=g;last=h;post("height",h,"","")}' +
  'addEventListener("load",function(e){if(!e.isTrusted)return;size();new ResizeObserver(size).observe(document.body);post("ready",0,"","")});' +
  'var m=document.getElementById("skynet-code"),B=m?JSON.parse(m.textContent):[];if(m)m.remove();' +
  "function run(i){if(i>=B.length)return;var b=B[i];" +
  'if(b.src){var s=document.createElement("script");s.src=b.src;s.onload=s.onerror=function(){run(i+1)};document.head.appendChild(s);return}' +
  "try{(0,eval)(b.code)}catch(x){err(x&&x.message||x)}run(i+1)}" +
  "run(0)})()";

/**
 * Hash a script for a CSP source expression.
 *
 * Args:
 *   source: The script text.
 *   subtle: The Web Crypto digest API.
 *
 * Returns:
 *   The `'sha256-...'` source expression.
 */
export async function scriptHash(source, subtle = globalThis.crypto.subtle) {
  const digest = new Uint8Array(
    await subtle.digest("SHA-256", new TextEncoder().encode(source)),
  );
  let binary = "";
  for (const byte of digest) binary += String.fromCharCode(byte);
  return `'sha256-${btoa(binary)}'`;
}

/**
 * Keep only the domains that are a plain https origin.
 *
 * A listed domain goes into the policy as a source, so a value with a space,
 * a quote or a semicolon could add a directive. Only the origin of an https
 * URL with no path, query or credentials stays.
 *
 * Args:
 *   domains: The domains the app sent.
 *
 * Returns:
 *   The valid origins, each once.
 */
export function httpsOrigins(domains) {
  if (!Array.isArray(domains)) return [];
  const out = new Set();
  for (const value of domains) {
    if (typeof value !== "string") continue;
    let url;
    try {
      url = new URL(value);
    } catch {
      continue;
    }
    const plain =
      url.pathname === "/" &&
      !url.search &&
      !url.hash &&
      !url.username &&
      !url.password;
    if (
      url.protocol === "https:" &&
      plain &&
      /^[a-z0-9.-]+$/.test(url.hostname)
    )
      out.add(url.origin);
  }
  return [...out];
}

/**
 * Build the inner document's content policy.
 *
 * Args:
 *   csp: `{disableNetworkRequests, connectDomains, resourceDomains}` from the
 *     app. Network is off unless `disableNetworkRequests` is exactly false.
 *   bootHash: The bootstrap's `'sha256-...'` source expression.
 *
 * Returns:
 *   The policy text.
 */
export function innerCsp(csp, bootHash) {
  const resources = httpsOrigins(csp?.resourceDomains);
  const connect =
    csp?.disableNetworkRequests === false
      ? httpsOrigins(csp?.connectDomains)
      : [];
  const list = (base, extra) => [...base, ...extra].join(" ");
  return [
    "default-src 'none'",
    `script-src ${list([bootHash, "'unsafe-eval'"], resources)}`,
    `style-src ${list(["'unsafe-inline'"], resources)}`,
    `img-src ${list(["data:", "blob:"], resources)}`,
    `font-src ${list(["data:"], resources)}`,
    `connect-src ${connect.length ? connect.join(" ") : "'none'"}`,
    "frame-src 'none'",
    "form-action 'none'",
    "base-uri 'none'",
  ].join("; ");
}

/**
 * Write a value as JSON that is safe inside a script element.
 *
 * Args:
 *   value: The value.
 *
 * Returns:
 *   JSON with every `<` escaped, so no text can close the element.
 */
export function scriptJson(value) {
  return JSON.stringify(value).replace(/</g, "\\u003c");
}

/**
 * Build the inner document for one run.
 *
 * The parser is inert (DOMParser): it runs no script and loads nothing. The
 * fragment's scripts leave the markup and become code blocks, after the
 * libraries, in their order. The model's text reaches the page only as JSON
 * in a text/plain block and as markup with no running script.
 *
 * Args:
 *   run: `{code, libraries, style}`: the HTML fragment, the library scripts
 *     as text, and the theme's CSS.
 *   policy: The inner policy text.
 *   parser: A DOMParser.
 *
 * Returns:
 *   The document's HTML, for the inner frame's srcdoc.
 */
export function innerDocument(run, policy, parser) {
  const doc = parser.parseFromString(
    "<!doctype html><html><head></head><body></body></html>",
    "text/html",
  );
  doc.body.innerHTML = typeof run.code === "string" ? run.code : "";
  const blocks = (Array.isArray(run.libraries) ? run.libraries : [])
    .filter((text) => typeof text === "string")
    .map((code) => ({ code }));
  for (const script of [...doc.body.querySelectorAll("script")]) {
    const src = script.getAttribute("src");
    if (src) {
      const [origin] = httpsOrigins([safeOrigin(src)]);
      if (origin) blocks.push({ src: new URL(src).href });
    } else blocks.push({ code: script.textContent ?? "" });
    script.remove();
  }
  // A meta refresh navigates with no script, a base element moves every
  // relative URL, and a resource hint resolves a host that the policy does
  // not check. A chart needs none of them.
  for (const element of [...doc.body.querySelectorAll("meta, base, link")])
    element.remove();
  const head =
    `<meta charset="utf-8">` +
    `<meta http-equiv="Content-Security-Policy" content="${escapeAttribute(policy)}">` +
    `<meta name="referrer" content="no-referrer">` +
    `<meta name="viewport" content="width=device-width,initial-scale=1">` +
    `<style>${String(run.style ?? "").replace(/<\/style/gi, "")}</style>`;
  return (
    `<!doctype html><html><head>${head}</head><body>${doc.body.innerHTML}` +
    `<script type="text/plain" id="skynet-code">${scriptJson(blocks)}</script>` +
    `<script>${BOOTSTRAP}</script></body></html>`
  );
}

/** Return the origin of an absolute URL, or an empty string. */
function safeOrigin(url) {
  try {
    return new URL(url).origin;
  } catch {
    return "";
  }
}

/** Escape text for a double-quoted attribute. */
function escapeAttribute(text) {
  return text
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;");
}

/**
 * Tell whether a message gives this page its channel to the app.
 *
 * In a browser the app is this page's parent. The page's own response sets
 * `frame-ancestors`, so only an app origin can frame it; the check also pins
 * the sender to the browser's ancestor origin where the browser has
 * `location.ancestorOrigins` (Chromium and WebKit). In the desktop app the
 * page is a top-level webview, and its preload posts the channel from the
 * page's own origin. No other window has that origin: the inner frame is
 * opaque.
 *
 * Args:
 *   event: The message event.
 *   win: This page's window.
 *
 * Returns:
 *   True when the message is the app's connect message, with its port.
 */
export function isConnect(event, win) {
  const data = event.data;
  if (
    !data ||
    typeof data !== "object" ||
    data.type !== CONNECT ||
    !event.ports?.[0]
  )
    return false;
  if (event.source === win) return event.origin === win.location.origin;
  if (win.parent === win || event.source !== win.parent) return false;
  const ancestors = win.location.ancestorOrigins;
  return !ancestors || ancestors.length === 0 || event.origin === ancestors[0];
}

/**
 * Reduce a blocked URI to the origin the app shows.
 *
 * Args:
 *   blocked: The violation's blockedURI.
 *
 * Returns:
 *   The URL's origin, or null for inline code, eval and other non-URLs.
 */
export function blockedOrigin(blocked) {
  if (typeof blocked !== "string" || !/^(https?|wss?):/i.test(blocked))
    return null;
  const origin = safeOrigin(blocked);
  return origin && origin !== "null" ? origin : null;
}

/**
 * Turn the inner document's message into the message for the app.
 *
 * Args:
 *   data: The message data.
 *   id: The run's id.
 *
 * Returns:
 *   The app message, or null for a message to drop.
 */
export function forwardInner(data, id) {
  if (!data || typeof data !== "object" || data.type !== INNER) return null;
  if (data.kind === "ready") return { type: "ready", id };
  if (
    data.kind === "height" &&
    typeof data.height === "number" &&
    Number.isFinite(data.height)
  )
    return {
      type: "height",
      id,
      height: Math.min(MAX_HEIGHT, Math.max(0, Math.ceil(data.height))),
    };
  if (data.kind === "error" && typeof data.message === "string")
    return { type: "error", id, message: data.message.slice(0, 2000) };
  if (data.kind === "violation") {
    const origin = blockedOrigin(data.message);
    const directive =
      typeof data.directive === "string" ? data.directive.slice(0, 40) : "";
    return origin ? { type: "violation", id, origin, directive } : null;
  }
  return null;
}

/**
 * Start the host page: wait for the app's channel, then run the code it sends.
 *
 * Args:
 *   win: This page's window.
 */
export function start(win) {
  const doc = win.document;
  for (const name of WEBRTC_NAMES) {
    try {
      Object.defineProperty(win, name, {
        value: undefined,
        writable: false,
        configurable: false,
      });
    } catch {
      // A name the browser does not have is already safe.
    }
  }
  const bootHash = scriptHash(BOOTSTRAP, win.crypto.subtle);
  let port = null;
  let frame = null;
  let runId = null;

  const run = async (data) => {
    if (typeof data.id !== "string" || typeof data.code !== "string") return;
    const policy = innerCsp(data.csp, await bootHash);
    frame?.remove();
    runId = data.id;
    frame = doc.createElement("iframe");
    frame.setAttribute("sandbox", "allow-scripts");
    frame.setAttribute("referrerpolicy", "no-referrer");
    frame.setAttribute("title", "visualization");
    frame.style.cssText = "display:block;width:100%;height:100vh;border:0";
    // A load after the first is the inner document navigating away: drop it.
    let loads = 0;
    const id = runId;
    frame.addEventListener("load", () => {
      if (++loads > 1 && id === runId) {
        frame?.remove();
        port?.postMessage({ type: "error", id, message: "" });
      }
    });
    frame.srcdoc = innerDocument(data, policy, new win.DOMParser());
    doc.body.append(frame);
  };

  win.addEventListener("message", (event) => {
    if (isConnect(event, win)) {
      port?.close();
      port = event.ports[0];
      port.onmessage = (e) => {
        if (e.data?.type === "runUserCode") void run(e.data);
      };
      return;
    }
    if (!frame || event.source !== frame.contentWindow) return;
    const out = forwardInner(event.data, runId);
    if (!out) return;
    if (out.type === "height") frame.style.height = `${out.height}px`;
    port?.postMessage(out);
  });
  // The hello carries no data, so any target origin is safe. The app checks
  // this page's origin before it sends the channel.
  if (win.parent !== win) win.parent.postMessage({ type: HELLO }, "*");
}

if (typeof window !== "undefined" && typeof document !== "undefined")
  start(window);
