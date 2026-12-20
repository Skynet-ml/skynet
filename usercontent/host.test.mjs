/**
 * Unit tests for the sandbox host page: the policy builder, the inner
 * document, the origin checks, the message forwarding, the headers, and the
 * bootstrap run in jsdom. jsdom comes from the frontend's dependencies.
 */

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { test } from "node:test";

import {
  BOOTSTRAP,
  CONNECT,
  INNER,
  MAX_HEIGHT,
  WEBRTC_NAMES,
  blockedOrigin,
  forwardInner,
  httpsOrigins,
  innerCsp,
  innerDocument,
  isConnect,
  scriptHash,
} from "./host.mjs";
import { responseHeaders } from "./serve.mjs";

const { JSDOM } = createRequire(
  new URL("../frontend/package.json", import.meta.url),
)("jsdom");
const parser = new new JSDOM("").window.DOMParser();
const HASH = "'sha256-test'";

test("scriptHash matches a sha256 of the text", async () => {
  const expected = `'sha256-${createHash("sha256").update(BOOTSTRAP).digest("base64")}'`;
  assert.equal(await scriptHash(BOOTSTRAP), expected);
});

test("httpsOrigins keeps only plain https origins", () => {
  assert.deepEqual(
    httpsOrigins([
      "https://cdn.example.com",
      "https://cdn.example.com/",
      "http://cdn.example.com",
      "https://cdn.example.com/path",
      "https://a.example.com?q=1",
      "https://u:p@a.example.com",
      "https://x.com; script-src *",
      "'unsafe-inline'",
      "*",
      42,
    ]),
    ["https://cdn.example.com"],
  );
  assert.deepEqual(httpsOrigins("https://cdn.example.com"), []);
});

test("innerCsp turns the network off by default", () => {
  const policy = innerCsp({}, HASH);
  assert.match(policy, /default-src 'none'/);
  assert.match(policy, /script-src 'sha256-test' 'unsafe-eval'(;|$)/);
  assert.match(policy, /connect-src 'none'/);
  assert.match(policy, /frame-src 'none'/);
  assert.match(policy, /form-action 'none'/);
  assert.match(policy, /base-uri 'none'/);
  assert.doesNotMatch(
    policy,
    /unsafe-inline'[^;]*script|script-src[^;]*unsafe-inline/,
  );
  assert.equal(innerCsp(undefined, HASH), policy);
});

test("innerCsp lists resource domains and opens connect only on request", () => {
  const csp = {
    resourceDomains: ["https://cdn.example.com"],
    connectDomains: ["https://api.example.com"],
  };
  const closed = innerCsp(csp, HASH);
  assert.match(
    closed,
    /script-src 'sha256-test' 'unsafe-eval' https:\/\/cdn\.example\.com/,
  );
  assert.match(closed, /img-src data: blob: https:\/\/cdn\.example\.com/);
  assert.match(closed, /connect-src 'none'/);
  const open = innerCsp({ ...csp, disableNetworkRequests: false }, HASH);
  assert.match(open, /connect-src https:\/\/api\.example\.com/);
  assert.match(
    innerCsp({ disableNetworkRequests: false }, HASH),
    /connect-src 'none'/,
  );
});

test("innerDocument moves scripts out of the markup, in order", () => {
  const html = innerDocument(
    {
      code: '<div id="a"></div><script>one()</script><p>x</p><script src="https://cdn.example.com/p.js"></script><script src="/rel.js"></script><script>two()</script>',
      libraries: ["lib()"],
      style: "body{color:red}</style><script>bad()</script>",
    },
    innerCsp({}, HASH),
    parser,
  );
  const doc = parser.parseFromString(html, "text/html");
  const scripts = [...doc.querySelectorAll("script")];
  assert.equal(scripts.length, 2);
  assert.equal(scripts[0].type, "text/plain");
  assert.equal(scripts[1].textContent, BOOTSTRAP);
  assert.deepEqual(JSON.parse(scripts[0].textContent), [
    { code: "lib()" },
    { code: "one()" },
    { src: "https://cdn.example.com/p.js" },
    { code: "two()" },
  ]);
  assert.ok(doc.getElementById("a"));
  assert.equal(
    doc.querySelector("style").textContent,
    "body{color:red}><script>bad()</script>",
  );
  assert.equal(
    doc
      .querySelector('meta[http-equiv="Content-Security-Policy"]')
      .getAttribute("content"),
    innerCsp({}, HASH),
  );
});

test("innerDocument drops meta, base and link elements and escapes script text", () => {
  const html = innerDocument(
    {
      code: '<meta http-equiv="refresh" content="0;url=https://x.example"><base href="https://x.example/"><link rel="dns-prefetch" href="//x.example"><script>a("</script><script>")</script>',
    },
    "default-src 'none'",
    parser,
  );
  const doc = parser.parseFromString(html, "text/html");
  assert.equal(
    doc.querySelectorAll("meta[http-equiv=refresh], base, link").length,
    0,
  );
  assert.equal(doc.querySelectorAll("script").length, 2);
  assert.doesNotMatch(doc.getElementById("skynet-code").textContent, /</);
});

test("innerDocument keeps every template inert and free of links", () => {
  const html = innerDocument(
    {
      code: '<div><template shadowrootmode="open"><link rel="preconnect" href="https://x.example"><template shadowroot="open"><meta http-equiv="refresh" content="0"></template></template></div>',
    },
    "default-src 'none'",
    parser,
  );
  const body = html.slice(html.indexOf("<body>"), html.indexOf("<script"));
  assert.equal(body, "<body><div><template><template></template></template></div>");
});

test("innerDocument drops noscript, which the frame parses as text", () => {
  const html = innerDocument(
    {
      code: '<noscript><!--</noscript><link rel="preconnect" href="https://x.example">--></noscript><p>chart</p>',
    },
    "default-src 'none'",
    parser,
  );
  const body = html.slice(html.indexOf("<body>"), html.indexOf("<script"));
  assert.equal(body, "<body><p>chart</p>");
});

function fakeWindow({
  parentOrigin = "https://app.example",
  ancestors = [parentOrigin],
} = {}) {
  const win = {
    location: {
      origin: "https://h.usercontent.example",
      ancestorOrigins: ancestors,
    },
  };
  win.parent = { name: "parent" };
  return win;
}

test("isConnect accepts the parent's connect message from the ancestor origin", () => {
  const win = fakeWindow();
  const port = {};
  const ok = {
    data: { type: CONNECT },
    ports: [port],
    source: win.parent,
    origin: "https://app.example",
  };
  assert.equal(isConnect(ok, win), true);
  assert.equal(
    isConnect({ ...ok, origin: "https://evil.example" }, win),
    false,
  );
  assert.equal(isConnect({ ...ok, source: {} }, win), false);
  assert.equal(isConnect({ ...ok, ports: [] }, win), false);
  assert.equal(isConnect({ ...ok, data: { type: "other" } }, win), false);
  assert.equal(isConnect({ ...ok, data: null }, win), false);
});

test("isConnect relies on frame-ancestors where ancestorOrigins is missing", () => {
  const win = fakeWindow({ ancestors: null });
  const msg = {
    data: { type: CONNECT },
    ports: [{}],
    source: win.parent,
    origin: "https://any.example",
  };
  assert.equal(isConnect(msg, win), true);
});

test("isConnect accepts the desktop preload's message from the page itself", () => {
  const win = fakeWindow();
  win.parent = win;
  const msg = {
    data: { type: CONNECT },
    ports: [{}],
    source: win,
    origin: win.location.origin,
  };
  assert.equal(isConnect(msg, win), true);
  assert.equal(isConnect({ ...msg, origin: "null" }, win), false);
  assert.equal(isConnect({ ...msg, source: {} }, win), false);
});

test("forwardInner checks and caps every message", () => {
  const m = (data) => forwardInner({ type: INNER, ...data }, "r1");
  assert.deepEqual(m({ kind: "ready" }), { type: "ready", id: "r1" });
  assert.deepEqual(m({ kind: "height", height: 12.2 }), {
    type: "height",
    id: "r1",
    height: 13,
  });
  assert.equal(m({ kind: "height", height: 1e9 }).height, MAX_HEIGHT);
  assert.equal(m({ kind: "height", height: -5 }).height, 0);
  assert.equal(m({ kind: "height", height: Number.NaN }), null);
  assert.equal(
    m({ kind: "error", message: "x".repeat(5000) }).message.length,
    2000,
  );
  assert.deepEqual(
    m({
      kind: "violation",
      message: "https://cdn.example.com/a.js?q=secret",
      directive: "script-src-elem",
    }),
    {
      type: "violation",
      id: "r1",
      origin: "https://cdn.example.com",
      directive: "script-src-elem",
    },
  );
  assert.equal(
    m({ kind: "violation", message: "inline", directive: "script-src" }),
    null,
  );
  assert.equal(m({ kind: "other" }), null);
  assert.equal(forwardInner({ kind: "ready" }, "r1"), null);
  assert.equal(forwardInner("ready", "r1"), null);
});

test("blockedOrigin keeps only the origin of a network URL", () => {
  assert.equal(blockedOrigin("wss://x.example:8443/s"), "wss://x.example:8443");
  assert.equal(blockedOrigin("eval"), null);
  assert.equal(blockedOrigin("data"), null);
  assert.equal(blockedOrigin(null), null);
});

test("responseHeaders sets frame-ancestors per environment", () => {
  const config = JSON.parse(
    readFileSync(new URL("./headers.json", import.meta.url), "utf8"),
  );
  const production = responseHeaders(config, "production");
  assert.match(
    production["Content-Security-Policy"],
    /^frame-ancestors https:\/\/skynetml\.com https:\/\/www\.skynetml\.com; frame-src 'self'; object-src 'none';/,
  );
  assert.equal(
    production["Permissions-Policy"],
    "camera=(), microphone=(), geolocation=(), storage-access=()",
  );
  assert.equal(production["Referrer-Policy"], "no-referrer");
  assert.match(
    responseHeaders(config, "staging")["Content-Security-Policy"],
    /^frame-ancestors https:\/\/staging\.skynetml\.com;/,
  );
  assert.throws(() => responseHeaders(config, "other"));
});

test("the bootstrap removes WebRTC, runs the blocks in order and reports", async () => {
  const posts = [];
  const html = innerDocument(
    {
      code: "<script>window.order.push('fragment')</script>",
      libraries: ["window.order.push('library')"],
    },
    "default-src 'none'",
    parser,
  );
  const dom = new JSDOM(html, {
    runScripts: "dangerously",
    beforeParse(win) {
      win.order = [];
      win.ResizeObserver = class {
        observe() {}
      };
      for (const name of WEBRTC_NAMES) win[name] = function Fake() {};
      Object.defineProperty(win, "parent", {
        value: { postMessage: (data) => posts.push(data) },
      });
    },
  });
  const win = dom.window;
  assert.deepEqual(win.order, ["library", "fragment"]);
  for (const name of WEBRTC_NAMES) {
    assert.equal(win[name], undefined, name);
    assert.equal(
      Reflect.set(win, name, function Again() {}),
      false,
      `${name} came back`,
    );
  }
  assert.equal(win.document.getElementById("skynet-code"), null);
  win.dispatchEvent(new win.ErrorEvent("error", { message: "boom" }));
  assert.ok(
    posts.some(
      (p) => p.type === INNER && p.kind === "error" && p.message === "boom",
    ),
  );
  await new Promise((resolve) =>
    win.addEventListener("load", () => setTimeout(resolve, 0)),
  );
  assert.ok(posts.some((p) => p.kind === "ready"));
  win.close();
});

test("the bootstrap keeps resource hints out of the page", () => {
  const html = innerDocument(
    { code: "<p>chart</p>" },
    "default-src 'none'",
    parser,
  );
  const dom = new JSDOM(html, {
    runScripts: "dangerously",
    beforeParse(win) {
      win.ResizeObserver = class {
        observe() {}
      };
      Object.defineProperty(win, "parent", { value: { postMessage() {} } });
    },
  });
  const { document } = dom.window;
  const link = () => document.head.appendChild(document.createElement("link"));
  const rels = [];
  let l = link();
  l.rel = "preconnect";
  rels.push(l.getAttribute("rel"));
  l = link();
  l.setAttribute("REL", "stylesheet dns-prefetch");
  rels.push(l.getAttribute("rel"));
  l = link();
  l.relList.add("icon", "prefetch");
  rels.push(l.getAttribute("rel"));
  l = link();
  l.relList.value = "preload";
  rels.push(l.getAttribute("rel"));
  const attr = document.createAttribute("rel");
  attr.value = "modulepreload";
  l = link();
  l.setAttributeNode(attr);
  rels.push(l.getAttribute("rel"));
  assert.deepEqual(rels, ["", "", "icon", "", ""]);
  const box = document.body.appendChild(document.createElement("div"));
  assert.throws(() => {
    box.innerHTML = "<LINK rel=preconnect href=https://x.test>";
  }, /link elements/);
  assert.throws(() => document.write("<p>"), /document.write/);
  box.innerHTML = "<b class=preconnect>ok</b>";
  box.firstChild.classList.add("prefetch");
  assert.equal(box.innerHTML, '<b class="preconnect prefetch">ok</b>');
  const frame = document.createElement("iframe");
  assert.throws(() => {
    frame.srcdoc = "<link rel=preconnect>";
  }, /srcdoc/);
  assert.throws(
    () => frame.setAttribute("srcdoc", "<iframe srcdoc=x>"),
    /srcdoc/,
  );
  frame.srcdoc = "<p>chart</p>";
  assert.equal(frame.getAttribute("srcdoc"), "<p>chart</p>");
  const parsed = new dom.window.DOMParser().parseFromString(
    "<template><div><template><link rel=preconnect></template></div></template>",
    "text/html",
  );
  const outer = parsed.querySelector("template").content;
  const inner = outer.querySelector("template").content;
  assert.equal(inner.firstChild.getAttribute("rel"), null);
  // A document without the bootstrap builds nodes that no setter checked.
  const other = new JSDOM(
    "<template><i><template><link rel=preconnect></template></i></template>",
  ).window.document;
  const copy = document.importNode(other.querySelector("template"), true);
  box.appendChild(copy);
  const deep = copy.content.querySelector("template").content;
  assert.equal(deep.firstChild.getAttribute("rel"), null);
  dom.window.close();
});
