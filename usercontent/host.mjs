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
 * - Fetches and loads are off unless the app lists domains. A navigation
 *   still resolves and connects to its host before the policy blocks it
 *   (see BOOTSTRAP), and a nested frame's src does the same.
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
 * Stop chart code from adding a resource hint at run time.
 *
 * A `<link>` with preconnect, dns-prefetch or a similar rel makes Chromium
 * resolve and connect to its host when the element goes into the page, and no
 * CSP directive checks it. A host name can carry chat data. A mutation
 * observer runs too late for this, so this function wraps these APIs before
 * the chart code runs:
 *
 * - The rel and relList properties of a link, and the attribute setters
 *   (setAttribute, setAttributeNS, Attr values, setAttributeNode,
 *   setNamedItem) drop a hint value from a rel.
 * - The HTML parser entry points of the page (innerHTML, outerHTML,
 *   insertAdjacentHTML, setHTML, setHTMLUnsafe, createContextualFragment,
 *   parseHTMLUnsafe, execCommand insertHTML) throw on markup with `<link`,
 *   a srcdoc or a declarative shadow root. document.write throws.
 * - An iframe's srcdoc, by property or attribute, throws on `<link` or a
 *   nested srcdoc, because the browser parses it with none of these wraps.
 * - The insertion methods (appendChild, insertBefore, replaceChild, append,
 *   prepend, replaceChildren, before, after, replaceWith, moveBefore,
 *   insertAdjacentElement, Range insertNode and surroundContents, and the
 *   document.body, table caption, tHead and tFoot setters) clean the
 *   incoming nodes first. DOMParser and XSLT results are cleaned the same
 *   way. Cleaning removes a hint rel and an unsafe srcdoc from the node and
 *   every node under it, also inside template contents. It empties a
 *   template nested more than 100 deep, and never throws.
 * - A mutation observer cleans the page, and every shadow root that
 *   attachShadow makes, after each change.
 *
 * It keeps its own copies of the built-ins it uses, so code that changes a
 * prototype later cannot turn the checks off. It is best effort. A way to
 * make a hint that it does not wrap (a browser API that comes later, for
 * example) would get past it. One insertion point has no wrap: the indexed
 * setter of a select's options (`select[0] = option`), which no script can
 * wrap. It lets in only a node that such an unwrapped way made. The observer
 * then removes that rel, but only after the browser has acted on it once.
 *
 * The bootstrap embeds this function as text, so it must use only its
 * argument and the globals of the frame.
 *
 * Args:
 *   W: The frame's window.
 */
function blockHints(W) {
  var R = Reflect.apply,
    D = Object.getOwnPropertyDescriptor,
    P = Object.defineProperty,
    Str = String,
    Err = Error,
    exec = RegExp.prototype.exec,
    test = RegExp.prototype.test,
    lower = String.prototype.toLowerCase,
    lists = new WeakSet(),
    listAdd = WeakSet.prototype.add,
    listHas = WeakSet.prototype.has;
  var HINT =
    /(^|[\t\n\f\r ])(dns-prefetch|preconnect|prefetch|prerender|preload|modulepreload)([\t\n\f\r ]|$)/i;
  var TAG = /<([^\t\n\f\r \/>:]+:)?link[\t\n\f\r \/>]/i;
  // A srcdoc inside a srcdoc holds its markup as entities, which no text
  // check of the outer value sees.
  var NESTED = /srcdoc/i;
  // The observer cannot see into a declarative shadow root, so markup cannot
  // make one. attachShadow roots are observed.
  var SHADOW = /shadowroot/i;
  // RegExp.prototype.test looks up `exec` on the pattern, so an own copy
  // keeps a replaced RegExp.prototype.exec out of the check.
  P(HINT, "exec", { value: exec });
  P(TAG, "exec", { value: exec });
  P(NESTED, "exec", { value: exec });
  P(SHADOW, "exec", { value: exec });
  function proto(name) {
    var C = W[name];
    return C && C.prototype;
  }
  function part(p, key, kind) {
    var d = p && D(p, key);
    return d && d[kind];
  }
  function hook(p, key, kind, make) {
    var d = p && D(p, key);
    if (!d || typeof d[kind] !== "function") return;
    d[kind] = make(d[kind]);
    P(p, key, d);
  }
  function hint(v) {
    return R(test, HINT, [v]);
  }
  function badFrame(v) {
    return R(test, TAG, [v]) || R(test, NESTED, [v]);
  }
  // Convert once: an object's toString can give a new value on each call.
  function clean(name, v) {
    v = Str(v);
    name = R(lower, Str(name), []);
    if (name === "srcdoc" && badFrame(v))
      throw new Err("Charts cannot put links or frames in a srcdoc.");
    return name === "rel" && hint(v) ? "" : v;
  }
  function markup(v) {
    if (v == null) return v;
    v = Str(v);
    if (R(test, TAG, [v])) throw new Err("Charts cannot add link elements.");
    if (R(test, NESTED, [v]) || R(test, SHADOW, [v]))
      throw new Err("Charts cannot add a srcdoc or a shadow root as markup.");
    return v;
  }
  var EP = proto("Element"),
    AP = proto("Attr"),
    NP = proto("Node"),
    LP = proto("HTMLLinkElement"),
    TP = proto("DOMTokenList"),
    SP = proto("ShadowRoot"),
    DP = proto("Document"),
    attrName = part(AP, "name", "get"),
    attrValue = part(AP, "value", "get"),
    attrSet = part(AP, "value", "set"),
    getAttr = part(EP, "getAttribute", "value"),
    removeAttr = part(EP, "removeAttribute", "value"),
    FP = proto("DocumentFragment"),
    queryEl = part(EP, "querySelectorAll", "value"),
    queryDoc = part(DP, "querySelectorAll", "value"),
    queryFrag = part(FP, "querySelectorAll", "value"),
    emptyFrag = part(FP, "replaceChildren", "value"),
    count = part(proto("NodeList"), "length", "get"),
    nodeType = part(NP, "nodeType", "get"),
    localName = part(EP, "localName", "get"),
    content = part(proto("HTMLTemplateElement"), "content", "get");
  // The textContent setter runs often on elements, so a type check comes
  // before the Attr getter, which throws for any other node.
  function nameOf(a) {
    try {
      return R(nodeType, a, []) === 2 ? R(attrName, a, []) : null;
    } catch (e) {
      return null;
    }
  }
  function cleanAttr(a) {
    var n = nameOf(a);
    if (n != null && clean(n, R(attrValue, a, [])) === "") R(attrSet, a, [""]);
  }
  function fix(el, level) {
    var v = R(getAttr, el, ["rel"]);
    if (v != null && hint(Str(v))) R(removeAttr, el, ["rel"]);
    v = R(getAttr, el, ["srcdoc"]);
    if (v != null && badFrame(Str(v))) R(removeAttr, el, ["srcdoc"]);
    if (content && R(localName, el, []) === "template") {
      var inner;
      try {
        inner = R(content, el, []);
      } catch (e) {}
      if (inner) scrub(inner, level + 1);
    }
  }
  // Clean a node and every node under it, template contents included. A
  // value that is not a node passes through. The level counts template
  // contents only. A custom element callback can start a new clean in the
  // middle of this one, and that clean must start again at level 0.
  function scrub(root, level) {
    level = level || 0;
    var t;
    try {
      t = R(nodeType, root, []);
    } catch (e) {
      return root;
    }
    var query =
      t === 1 ? queryEl : t === 9 ? queryDoc : t === 11 ? queryFrag : null;
    if (!query) return root;
    // Only template contents reach a level above 0, so a root this deep is
    // a fragment. Emptying it fails closed; a throw would stop the observer's
    // pass.
    if (level > 100) {
      R(emptyFrag, root, []);
      return root;
    }
    if (t === 1) fix(root, level);
    var all = R(query, root, ["[rel],[srcdoc],template"]);
    for (var i = 0, n = R(count, all, []); i < n; i++) fix(all[i], level);
    return root;
  }
  hook(EP, "setAttribute", "value", function (old) {
    return function (n, v) {
      if (arguments.length < 2) return R(old, this, arguments);
      n = Str(n);
      return R(old, this, [n, clean(n, v)]);
    };
  });
  hook(EP, "setAttributeNS", "value", function (old) {
    return function (ns, n, v) {
      if (arguments.length < 3) return R(old, this, arguments);
      n = Str(n);
      return R(old, this, [ns, n, clean(n, v)]);
    };
  });
  function attrIn(old) {
    return function (a) {
      cleanAttr(a);
      return R(old, this, arguments);
    };
  }
  hook(EP, "setAttributeNode", "value", attrIn);
  hook(EP, "setAttributeNodeNS", "value", attrIn);
  hook(proto("NamedNodeMap"), "setNamedItem", "value", attrIn);
  hook(proto("NamedNodeMap"), "setNamedItemNS", "value", attrIn);
  function attrText(old) {
    return function (v) {
      var n = nameOf(this);
      return R(old, this, [n == null ? v : clean(n, v == null ? "" : v)]);
    };
  }
  hook(AP, "value", "set", attrText);
  hook(NP, "nodeValue", "set", attrText);
  hook(NP, "textContent", "set", attrText);
  hook(proto("HTMLIFrameElement"), "srcdoc", "set", function (old) {
    return function (v) {
      return R(old, this, [clean("srcdoc", v)]);
    };
  });
  function relText(old) {
    return function (v) {
      return R(old, this, [clean("rel", v)]);
    };
  }
  hook(LP, "rel", "set", relText);
  hook(LP, "relList", "set", relText);
  hook(LP, "relList", "get", function (old) {
    return function () {
      var list = R(old, this, []);
      R(listAdd, lists, [list]);
      return list;
    };
  });
  function isRel(list) {
    return R(listHas, lists, [list]);
  }
  hook(TP, "add", "value", function (old) {
    return function () {
      if (!isRel(this)) return R(old, this, arguments);
      var keep = [];
      for (var i = 0; i < arguments.length; i++) {
        var t = Str(arguments[i]);
        if (!hint(t)) keep[keep.length] = t;
      }
      return R(old, this, keep);
    };
  });
  hook(TP, "replace", "value", function (old) {
    return function (a, b) {
      if (!isRel(this) || arguments.length < 2) return R(old, this, arguments);
      b = Str(b);
      return hint(b) ? false : R(old, this, [a, b]);
    };
  });
  hook(TP, "toggle", "value", function (old) {
    return function (t, force) {
      if (!isRel(this) || arguments.length < 1) return R(old, this, arguments);
      t = Str(t);
      if (hint(t)) return false;
      return R(old, this, arguments.length > 1 ? [t, force] : [t]);
    };
  });
  hook(TP, "value", "set", function (old) {
    return function (v) {
      return R(old, this, [isRel(this) ? clean("rel", v) : v]);
    };
  });
  function markupIn(old) {
    return function (v) {
      return R(old, this, [markup(v)]);
    };
  }
  hook(EP, "innerHTML", "set", markupIn);
  hook(EP, "outerHTML", "set", markupIn);
  hook(SP, "innerHTML", "set", markupIn);
  hook(EP, "setHTMLUnsafe", "value", markupIn);
  hook(EP, "setHTML", "value", markupIn);
  hook(SP, "setHTMLUnsafe", "value", markupIn);
  hook(SP, "setHTML", "value", markupIn);
  hook(proto("Range"), "createContextualFragment", "value", markupIn);
  hook(W.Document, "parseHTMLUnsafe", "value", markupIn);
  hook(EP, "insertAdjacentHTML", "value", function (old) {
    return function (where, v) {
      if (arguments.length < 2) return R(old, this, arguments);
      return R(old, this, [where, markup(v)]);
    };
  });
  hook(DP, "execCommand", "value", function (old) {
    return function (command, ui, v) {
      if (arguments.length < 1) return R(old, this, arguments);
      command = Str(command);
      if (R(lower, command, []) === "inserthtml") v = markup(v);
      return R(old, this, arguments.length > 2 ? [command, ui, v] : [command]);
    };
  });
  // Two writes can each hold half of a tag, so no check of one call is
  // enough. A chart has no use for document.write.
  function noWrite() {
    return function () {
      throw new Err("Charts cannot use document.write.");
    };
  }
  hook(DP, "write", "value", noWrite);
  hook(DP, "writeln", "value", noWrite);
  // A node that a parser builds away from the page (DOMParser, XSLT, a
  // template) fetches nothing until it goes into the page, so every way in
  // cleans it first. Its markup never passed a text check.
  function nodesIn(old) {
    return function () {
      for (var i = 0; i < arguments.length; i++) scrub(arguments[i]);
      return R(old, this, arguments);
    };
  }
  var CP = proto("CharacterData"),
    YP = proto("DocumentType"),
    TBP = proto("HTMLTableElement");
  hook(NP, "appendChild", "value", nodesIn);
  hook(NP, "insertBefore", "value", nodesIn);
  hook(NP, "replaceChild", "value", nodesIn);
  for (var p of [EP, DP, FP]) {
    hook(p, "append", "value", nodesIn);
    hook(p, "prepend", "value", nodesIn);
    hook(p, "replaceChildren", "value", nodesIn);
    hook(p, "moveBefore", "value", nodesIn);
  }
  for (var q of [EP, CP, YP]) {
    hook(q, "before", "value", nodesIn);
    hook(q, "after", "value", nodesIn);
    hook(q, "replaceWith", "value", nodesIn);
  }
  hook(EP, "insertAdjacentElement", "value", nodesIn);
  hook(proto("Range"), "insertNode", "value", nodesIn);
  hook(proto("Range"), "surroundContents", "value", nodesIn);
  hook(DP, "body", "set", nodesIn);
  hook(TBP, "caption", "set", nodesIn);
  hook(TBP, "tHead", "set", nodesIn);
  hook(TBP, "tFoot", "set", nodesIn);
  hook(proto("HTMLSelectElement"), "add", "value", nodesIn);
  hook(proto("HTMLOptionsCollection"), "add", "value", nodesIn);
  function parsed(old) {
    return function () {
      return scrub(R(old, this, arguments));
    };
  }
  hook(proto("DOMParser"), "parseFromString", "value", parsed);
  hook(proto("XSLTProcessor"), "transformToDocument", "value", parsed);
  hook(proto("XSLTProcessor"), "transformToFragment", "value", parsed);
  var doc = W.document,
    roots = [],
    observe = part(proto("MutationObserver"), "observe", "value"),
    watch = null,
    what = {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["rel", "srcdoc"],
    };
  if (W.MutationObserver && observe && doc && queryDoc) {
    watch = new W.MutationObserver(function () {
      scrub(doc);
      for (var i = 0; i < roots.length; i++) scrub(roots[i]);
    });
    R(observe, watch, [doc, what]);
  }
  // A document observer does not see into a shadow root, closed or open.
  hook(EP, "attachShadow", "value", function (old) {
    return function () {
      var root = R(old, this, arguments);
      if (watch) {
        roots[roots.length] = root;
        R(observe, watch, [root, what]);
      }
      return root;
    };
  });
}

/**
 * The only inline script that the inner document runs. Its hash is in the
 * inner policy, so this exact text must not change at run time.
 *
 * It sets the WebRTC names to undefined, read-only and not configurable, so
 * no later code can put them back. It runs `blockHints`. It cancels the
 * frame's own navigations where the Navigation API exists. That cancel is
 * only a first step: the host page's `frame-src 'self'` is what blocks a
 * navigation of this frame to another site, because the browser checks it
 * against the policy of the frame's parent. The browser can still resolve
 * and connect to the target host before it blocks the request, so a host
 * name with chat data in it can reach an attacker's DNS server. A nested
 * frame that the code makes or points at another site leaks the same way,
 * although `frame-src 'none'` blocks its load. It then reads the code blocks
 * from the JSON in `#skynet-code` and runs them in order: text with eval, a
 * listed URL as a script element. The `parent` and `post` names stay in its
 * closure, but the code can still post its own messages, so this page and the
 * app treat every message as untrusted.
 */
export const BOOTSTRAP =
  '(function(){"use strict";var P=parent,W=window;' +
  `${JSON.stringify(WEBRTC_NAMES)}.forEach(function(k){try{Object.defineProperty(W,k,{value:undefined,writable:false,configurable:false})}catch(e){}});` +
  `(${blockHints})(W);` +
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
  // HTML does not always parse back to the tree it came from: some markup
  // that this check passes becomes a new tree, with a link or a shadow root,
  // in the frame's parse. So the check runs on a fresh parse of its own
  // output until the output stops changing, and markup that never settles
  // is dropped. A script that only the fresh parse makes goes too.
  let html = stripped(doc.body);
  for (let round = 0; ; round++) {
    doc.body.innerHTML = html;
    const again = stripped(doc.body);
    if (again === html) break;
    html = round < 2 ? again : "";
  }
  const head =
    `<meta charset="utf-8">` +
    `<meta http-equiv="Content-Security-Policy" content="${escapeAttribute(policy)}">` +
    `<meta name="referrer" content="no-referrer">` +
    `<meta name="viewport" content="width=device-width,initial-scale=1">` +
    `<style>${String(run.style ?? "").replace(/<\/style/gi, "")}</style>`;
  return (
    `<!doctype html><html><head>${head}</head><body>${html}` +
    `<script type="text/plain" id="skynet-code">${scriptJson(blocks)}</script>` +
    `<script>${BOOTSTRAP}</script></body></html>`
  );
}

/**
 * Remove what a chart's static markup must not hold, and serialize the rest.
 *
 * A meta refresh navigates with no script, a base element moves every
 * relative URL, and a resource hint resolves a host that the policy does not
 * check. A chart needs none of them. The host's parser runs with scripting
 * off and the frame's parser with scripting on, so a noscript element holds
 * markup here and text there: a comment in it can close it in the frame and
 * add a link. A chart has no use for noscript. A declarative shadow root
 * would put a template's content in the page before the bootstrap runs, so
 * every template, at every depth, stays inert. This removes only the
 * elements in the markup; `blockHints` stops the code from adding them at
 * run time.
 *
 * Args:
 *   body: The parsed body. It changes in place.
 *
 * Returns:
 *   The body's HTML.
 */
function stripped(body) {
  const roots = [body];
  while (roots.length) {
    const root = roots.pop();
    for (const element of [
      ...root.querySelectorAll("meta, base, link, noscript, script"),
    ])
      element.remove();
    // A frame's src resolves and connects to its host before the policy
    // blocks the load; only the code can still set one.
    for (const frame of root.querySelectorAll("iframe[src], frame[src]"))
      frame.removeAttribute("src");
    for (const template of root.querySelectorAll("template")) {
      template.removeAttribute("shadowrootmode");
      template.removeAttribute("shadowroot");
      roots.push(template.content);
    }
  }
  return body.innerHTML;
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
