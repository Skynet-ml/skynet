/**
 * The documents the artifact preview frame loads. The frame has
 * `sandbox="allow-scripts"` and no `allow-same-origin`, so its origin is
 * opaque: it cannot read the app's cookies, storage or DOM. Every document
 * adds a content policy. The documents that run scripts also add a hook that
 * keeps same-page links in the frame, says when the document loaded, and posts
 * the frame's errors to the parent, which shows them and never sends them to
 * the agent on its own. The SVG document runs no scripts and keeps no link
 * targets, so nothing in it can move the frame.
 */

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { bridgeClient } from "./bridge-client.ts";
import type { ArtifactKind } from "./types";

/** The `type` of the message a frame posts for an uncaught error. */
export const FRAME_ERROR = "skynet-artifact-error";
/** The `type` of the message a frame posts when its document leaves. */
export const FRAME_LEFT = "skynet-artifact-left";
/** The `type` of the message a frame posts when its own document loaded. */
export const FRAME_READY = "skynet-artifact-ready";

// The diagram and React previews load their pinned runtimes from this CDN.
// Each script carries its file's SHA-384 hash, so a changed file does not run.
const CDN = "https://cdn.jsdelivr.net";
const MERMAID = script(
  `${CDN}/npm/mermaid@11.4.1/dist/mermaid.min.js`,
  "sha384-rbtjAdnIQE/aQJGEgXrVUlMibdfTSa4PQju4HDhN3sR2PmaKFzhEafuePsl9H/9I",
);
const REACT = script(
  `${CDN}/npm/react@18.3.1/umd/react.production.min.js`,
  "sha384-DGyLxAyjq0f9SPpVevD6IgztCFlnMF6oW/XQGmfe+IsZ8TqEiDrcHkMLKI6fiB/Z",
);
const REACT_DOM = script(
  `${CDN}/npm/react-dom@18.3.1/umd/react-dom.production.min.js`,
  "sha384-gTGxhz21lVGYNMcdJOyq01Edg0jhn/c22nsx0kyqP0TxaV5WVdsSH1fSDUf5YJj1",
);
const BABEL = script(
  `${CDN}/npm/@babel/standalone@7.26.4/babel.min.js`,
  "sha384-x/ilTFv/u/eu6YSmkFDZl5V5Mm/pkxxcVv2cVJOrr1J0rvILhMvRBCy6yA75wYBj",
);

function script(src: string, integrity: string): string {
  return `<script src="${src}" integrity="${integrity}" crossorigin="anonymous"></script>`;
}

// The policy limits what a preview loads; it does not stop every way out.
// With no connect-src, fetch, XHR, WebSocket and beacons fail, and images
// come only from data and blob URLs. form-action and base-uri stop a form
// post and a base URL that points links elsewhere. A preview can still send
// data out: CSP does not cover WebRTC or DNS lookups, scripts and styles can
// request any path on the CDN, and the frame can move itself to another page
// with data in the URL. The sandbox keeps the app's cookies, storage and DOM
// away. What can leave is the artifact's own content, what the user types into
// the preview, what the bridge gives it (the rows of its bound dataset and its
// stored values, SKY-1049), and the app page's URL: a srcdoc document takes the parent's URL
// as its base, so document.baseURI shows the page's path and query. A frame
// that runs scripts shows only while its own document says it loaded. When the
// document leaves, ArtifactFrame hides the frame, and removes it unless the
// document says it loaded again in time, as a reload does. So a move, also one
// before the first load, does not show the other page.
// The hook is a guard against mistakes, not against a hostile artifact: the
// artifact's code runs in the same document and can remove the hook's
// listeners, for example with document.open(). It then can move the frame to
// a page that never ends its load, and that page stays on screen.
const CSP = [
  "default-src 'none'",
  `script-src 'unsafe-inline' 'unsafe-eval' ${CDN}`,
  `style-src 'unsafe-inline' ${CDN}`,
  "img-src data: blob:",
  `font-src data: ${CDN}`,
  "form-action 'none'",
  "base-uri 'none'",
].join("; ");

// A page that an agent drew in a chat of the local engine works as in T3: it reads data
// from the network, runs its own forms and holds other pages. T3 sets no source list for
// it, only a sandbox (apps/server/src/http.ts, HTML_CONTENT_SECURITY_POLICY).
// So http: and ws: are open, also for the addresses of this computer: a policy cannot name
// an address to refuse. The opaque origin keeps the app's cookies, storage and answers away
// from the page, and the engine and the API of Skynet refuse a call without a token
// (test_local_mode.py, test_local_mode_gives_a_page_of_an_agent_nothing).
// In T3 the answer to a plain form takes the place of the page. Here a frame that left its
// document goes away (ArtifactFrame), so form-action keeps the page: its scripts still get
// the submit and can send the data with fetch.
const REMOTE_CSP = [
  "default-src 'unsafe-inline' 'unsafe-eval' http: https: ws: wss: data: blob:",
  "form-action 'none'",
  "base-uri http: https:",
].join("; ");

/**
 * The sandbox of a page with `remote`. It must never get `allow-same-origin`, and no `allow-popups`:
 * the desktop app opens each window in the user's browser, also one that no click asked for.
 */
export const REMOTE_SANDBOX = "allow-scripts allow-forms allow-downloads";

// `window.open` of such a page asks for a link, as a click on a link does in T3's page script.
// The host opens it only after the user acted in the frame (PageFrame).
const OPEN_AS_LINK =
  `<script>(function(){var P=parent;window.open=function(u){try{` +
  `if(u)P.postMessage({jsonrpc:"2.0",method:"ui/open-link",params:{url:new URL(u,document.baseURI).href}},"*")` +
  `}catch(e){}return null}})()</script>`;

/**
 * Write a value as JSON that is safe inside an inline script.
 *
 * Args:
 *   value: The value to embed.
 *
 * Returns:
 *   JSON with every `<` escaped, so no text can close the script tag.
 */
export function scriptJson(value: unknown): string {
  return JSON.stringify(value).replace(/</g, "\\u003c");
}

function errorHook(token: string): string {
  const t = scriptJson(token);
  const type = scriptJson(FRAME_ERROR);
  const left = scriptJson(FRAME_LEFT);
  const ready = scriptJson(FRAME_READY);
  // The hook keeps `parent` before the artifact's code runs, which can replace the global.
  // The token lives only in the hook's closure and the hook's script removes itself, so
  // the artifact cannot read it and a page the frame moves to cannot say it is ready.
  // A srcdoc document resolves `#id` against the app's URL, so a same-page link would
  // load another page into the frame. The hook sets the frame's own hash instead, so the
  // browser finds the target, sets :target and fires hashchange.
  return (
    `<script>(function(){"use strict";var P=parent,T=${t},S=document.currentScript;if(S)S.remove();` +
    `function send(m){P.postMessage({type:${type},token:T,message:m==null?"":String(m).slice(0,2000)},"*")}` +
    // The mermaid document reports its render error through this global. The artifact can
    // call it too, but it can only post its own text: the app shows the text as a notice
    // and sends it to the agent only when the user clicks.
    `window.__skynetError=send;` +
    // The URL parser trims C0 control characters and spaces, an inline SVG link may use
    // xlink:href, and the path finds a link inside an open shadow root. A click on a
    // control inside the link is the control's, so the link does not follow it. A text
    // field has no click of its own, so the link follows a click on it. An `a` with no
    // href is no link, so the search goes on to the element around it.
    `function frag(e){var p=e.composedPath(),a=null,X="http://www.w3.org/1999/xlink";for(var i=0;!a&&i<p.length;i++){var n=p[i].localName;` +
    `if(n==="button"||n==="label"||n==="summary"||` +
    `n==="input"&&/^(checkbox|radio|submit|image|reset|button|file|color)$/.test(p[i].type))return null;` +
    `if((n==="a"||n==="area")&&(p[i].hasAttribute("href")||p[i].hasAttributeNS(X,"href")))a=p[i]}` +
    `var h=a&&(a.getAttribute("href")||a.getAttributeNS(X,"href")||"").replace(/^[\\0- ]+|[\\0- ]+$/g,"");return h&&h.charAt(0)==="#"?h:null}` +
    // The capture listener adds the jump as the last listener of this click: on the window,
    // or on the link for a click that does not bubble. So every handler of the artifact
    // runs first, and a click they cancel stays theirs. A handler that stops the click
    // keeps it from the window, so a stop, by any of the Event methods or cancelBubble,
    // blocks the other page at once and jumps after the handlers finish, unless one of
    // them cancels the click. Limits: after a stop, later handlers on the same element see
    // the click as cancelled; an inline handler that stops the click and returns false
    // still jumps; Event methods taken from a child frame get past the hook; and a click
    // that a script makes inside a shadow root with no composed flag, or a click on a link
    // inside a closed shadow root, is not seen, so its link moves the frame and the frame goes.
    `var EP=Event.prototype,PD=EP.preventDefault,live=new WeakMap(),pend=[];` +
    `function stop(e){var s=live.get(e);if(!s||s.stopped)return;s.stopped=true;if(e.defaultPrevented)return;PD.call(e);s.after=true;` +
    `setTimeout(function(){if(!s.own)location.hash=s.h},0)}` +
    `EP.preventDefault=function(){var s=live.get(this);if(s&&s.after)s.own=true;else PD.call(this)};` +
    `["stopPropagation","stopImmediatePropagation"].forEach(function(n){var f=EP[n];EP[n]=function(){f.call(this);stop(this)}});` +
    `function prop(n,set){var d=Object.getOwnPropertyDescriptor(EP,n);Object.defineProperty(EP,n,{configurable:true,enumerable:d.enumerable,get:d.get,set:function(v){set.call(this,v,d.set)}})}` +
    `prop("cancelBubble",function(v,f){f.call(this,v);if(v)stop(this)});` +
    `prop("returnValue",function(v,f){if(!v&&live.has(this))this.preventDefault();else f.call(this,v)});` +
    `addEventListener("click",function(e){` +
    // A stopped click never reaches its jump listener, so the next click removes it. A
    // click that a handler starts inside this one must not remove this click's listener.
    `pend=pend.filter(function(x){if(x.e.eventPhase!==0)return true;x.t.removeEventListener("click",x.fn)});` +
    `var h=frag(e);if(h===null)return;var s={h:h,stopped:false,after:false,own:false},t=e.bubbles?window:e.composedPath()[0];live.set(e,s);` +
    `function fn(ev){if(ev!==e)return;t.removeEventListener("click",fn);if(s.stopped||e.defaultPrevented)return;PD.call(e);location.hash=h}` +
    `pend.push({e:e,t:t,fn:fn});t.addEventListener("click",fn)},true);` +
    `addEventListener("error",function(e){send(e.message||e.error)});` +
    `addEventListener("unhandledrejection",function(e){send(e.reason&&e.reason.message||e.reason)});` +
    // The hook's listeners come first, so the artifact cannot stop them. A load event the
    // artifact makes is not trusted, and the artifact cannot change isTrusted. A forged
    // pagehide would make the host count one leave too many and miss a later move.
    `addEventListener("load",function(e){if(e.isTrusted&&e.target===document)P.postMessage({type:${ready},token:T},"*")},true);` +
    `addEventListener("pagehide",function(e){if(e.isTrusted)P.postMessage({type:${left},token:T},"*")},true);})()</script>`
  );
}

function attr(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
}

function head(token: string | null, style = "", policy = CSP, base = ""): string {
  // A null token adds no error hook and no bridge client. SVG runs no scripts; a diagram
  // passes null too and adds the error hook itself, since it never calls the bridge.
  return (
    `<!doctype html><meta charset="utf-8">` +
    `<meta http-equiv="Content-Security-Policy" content="${attr(policy)}">` +
    `${base ? `<base href="${attr(base)}">` : ""}<meta name="viewport" content="width=device-width,initial-scale=1">` +
    `${token === null ? "" : errorHook(token) + bridgeClient(scriptJson(token))}${style ? `<style>${style}</style>` : ""}`
  );
}

const DIAGRAM_STYLE =
  "html,body{margin:0;background:#fff}body{display:grid;place-items:center;min-height:100vh}svg{max-width:100%}";

function diagramDocument(source: string, token: string): string {
  // A diagram never calls the bridge, so it gets the error hook and no bridge client.
  return (
    `${head(null, DIAGRAM_STYLE)}${errorHook(token)}${MERMAID}` +
    `<div id="out"></div><script>` +
    `mermaid.initialize({startOnLoad:false,securityLevel:"strict"});` +
    `mermaid.render("d",${scriptJson(source)}).then(function(r){document.getElementById("out").innerHTML=r.svg},function(e){__skynetError(e&&e.message||e)});` +
    `</script>`
  );
}

function reactDocument(source: string, token: string): string {
  // The component is a module: Babel turns its imports into require calls,
  // which the shim answers with the frame's one React.
  return (
    `${head(token, "html,body{margin:0}")}${REACT}${REACT_DOM}${BABEL}` +
    `<div id="root"></div><script>(function(){` +
    `var mods={react:React,"react-dom":ReactDOM,"react-dom/client":ReactDOM};` +
    `function req(n){if(n in mods)return mods[n];throw new Error("Cannot import "+n)}` +
    `var code=Babel.transform(${scriptJson(source)},{filename:"App.tsx",presets:["react",["typescript",{isTSX:true,allExtensions:true}]],plugins:["transform-modules-commonjs"]}).code;` +
    `var module={exports:{}};new Function("require","module","exports","React",code)(req,module,module.exports,React);` +
    `var App=module.exports.default||module.exports.App||Object.values(module.exports).find(function(v){return typeof v==="function"});` +
    `if(!App)throw new Error("The component has no default export");` +
    `ReactDOM.createRoot(document.getElementById("root")).render(React.createElement(App));` +
    `})()</script>`
  );
}

/**
 * Build the frame's document for the built bundle of an app artifact (SKY-1055).
 *
 * The bundle's page runs in the same sandbox as an html artifact. Its
 * relative URLs resolve against the bundle's frame route, which serves the
 * bundle's other files, and the policy lets the page load only from that
 * route. Data calls go through the bridge client, as in an html artifact.
 * An absolute path such as `/assets/app.js` resolves to the API's root and
 * does not load, so the bundle must use relative paths.
 *
 * Args:
 *   html: The bundle's `index.html`.
 *   base: The absolute URL of the bundle's frame route; it ends in `/`.
 *   token: A random value the frame echoes in its messages.
 *
 * Returns:
 *   The frame's `srcdoc`.
 */
export function appDocument(html: string, base: string, token: string): string {
  // A source with a path that ends in "/" matches every file under it, and no other path.
  const policy = [
    "default-src 'none'",
    `script-src 'unsafe-inline' 'unsafe-eval' ${base}`,
    `style-src 'unsafe-inline' ${base}`,
    `img-src data: blob: ${base}`,
    `media-src data: blob: ${base}`,
    `font-src data: ${base}`,
    `connect-src ${base}`,
    "form-action 'none'",
    `base-uri ${base}`,
  ].join("; ");
  return head(token, "", policy, base) + html;
}

/**
 * Build the preview frame's document for an artifact.
 *
 * Args:
 *   kind: The artifact's kind; only html, svg, diagram and react draw in a frame.
 *   content: The artifact's text. SVG must be sanitized first.
 *   token: A random value the frame echoes in its error messages.
 *   remote: Whether an html page may use any web address.
 *
 * Returns:
 *   doc: the frame's `srcdoc`; scripts: whether the frame may run scripts.
 *   Null for a kind that does not draw in a frame.
 */
export function frameDocument(
  kind: ArtifactKind,
  content: string,
  token: string,
  remote = false,
): { doc: string; scripts: boolean } | null {
  switch (kind) {
    case "html":
      // The page's own doctype and head tags after this head are parsed into
      // the same document, and a later policy can only narrow this one.
      return { doc: head(token, "", remote ? REMOTE_CSP : CSP) + (remote ? OPEN_AS_LINK : "") + content, scripts: true };
    case "svg":
      return {
        doc:
          head(null, "html,body{margin:0;height:100%;background:#fff}body{display:grid;place-items:center}svg{max-width:100%;max-height:100vh}") +
          content,
        scripts: false,
      };
    case "diagram":
      return { doc: diagramDocument(content, token), scripts: true };
    case "react":
      return { doc: reactDocument(content, token), scripts: true };
    default:
      return null;
  }
}

/**
 * Read an error message that a preview frame posted.
 *
 * Args:
 *   data: The message event's data.
 *   token: The token the frame's document was built with.
 *
 * Returns:
 *   The error text, empty when the error had none, or null when the
 *   message is not this frame's error.
 */
export function parseFrameError(data: unknown, token: string): string | null {
  if (!data || typeof data !== "object") return null;
  const d = data as { type?: unknown; token?: unknown; message?: unknown };
  if (d.type !== FRAME_ERROR || d.token !== token || typeof d.message !== "string") return null;
  return d.message;
}

/**
 * Tell whether a message says that a preview frame's document left.
 *
 * Args:
 *   data: The message event's data.
 *   token: The token the frame's document was built with.
 *
 * Returns:
 *   True when the message is this frame's leave message.
 */
export function isFrameLeft(data: unknown, token: string): boolean {
  return isFrameMessage(data, FRAME_LEFT, token);
}

/**
 * Tell whether a message says that a preview frame's own document loaded.
 *
 * Args:
 *   data: The message event's data.
 *   token: The token the frame's document was built with.
 *
 * Returns:
 *   True when the message is this frame's ready message.
 */
export function isFrameReady(data: unknown, token: string): boolean {
  return isFrameMessage(data, FRAME_READY, token);
}

function isFrameMessage(data: unknown, type: string, token: string): boolean {
  if (!data || typeof data !== "object") return false;
  const d = data as { type?: unknown; token?: unknown };
  return d.type === type && d.token === token;
}

const EXTENSIONS: Record<ArtifactKind, string> = {
  markdown: "md",
  code: "txt",
  html: "html",
  svg: "svg",
  diagram: "mmd",
  react: "tsx",
  component_view: "json",
  app: "txt",
};

/**
 * Name the download of an artifact.
 *
 * Args:
 *   title: The artifact's title.
 *   kind: The artifact's kind.
 *
 * Returns:
 *   A safe file name that ends in the kind's extension. A code artifact's
 *   title names its language, so a title with an extension keeps it.
 */
export function downloadName(title: string, kind: ArtifactKind): string {
  const base = title.trim().replace(/[\\/:*?"<>|\u0000-\u001f]+/g, "-") || "artifact";
  if (kind === "code" && /\.[a-z][a-z0-9+#]{0,9}$/i.test(base)) return base;
  const ext = `.${EXTENSIONS[kind]}`;
  return base.toLowerCase().endsWith(ext) ? base : `${base}${ext}`;
}

/**
 * Find the grammar name for an artifact's code view.
 *
 * Args:
 *   kind: The artifact's kind.
 *   title: The artifact's title; a code artifact's extension names its language.
 *
 * Returns:
 *   A language name for the highlighter, or "text".
 */
export function codeLanguage(kind: ArtifactKind, title: string): string {
  if (kind === "code") return /\.([a-z0-9+#]{1,10})$/i.exec(title.trim())?.[1]?.toLowerCase() ?? "text";
  const byKind: Partial<Record<ArtifactKind, string>> = {
    markdown: "markdown",
    html: "html",
    svg: "xml",
    react: "tsx",
    component_view: "json",
  };
  return byKind[kind] ?? "text";
}
