import test from "node:test";
import assert from "node:assert/strict";

import {
  FIX_ERROR_MAX,
  canGuardNavigation,
  VISUALIZATION_MAX_HEIGHT,
  VISUALIZATION_MESSAGE,
  isVisualizationFragment,
  quotableError,
  readVisualizationMessage,
  visualizationDocument,
} from "./visualization-frame.ts";

const THEME = { dark: false, background: "#fff", foreground: "#111" };

test("isVisualizationFragment takes an HTML fragment and refuses an empty fence or a whole page", () => {
  assert.equal(
    isVisualizationFragment('<div id="c"></div><script>c.append(Plot.plot({}))</script>'),
    true,
  );
  assert.equal(isVisualizationFragment("  \n "), false);
  assert.equal(isVisualizationFragment("<!DOCTYPE html><p>x</p>"), false);
  assert.equal(isVisualizationFragment("<html><body>x</body></html>"), false);
  assert.equal(isVisualizationFragment("<BODY>x"), false);
  assert.equal(isVisualizationFragment("x".repeat(200_001)), false);
});

test("visualizationDocument puts a strict CSP, the theme, the hook and the runtime before the fragment", () => {
  const doc = visualizationDocument(
    "<p>chart</p>",
    ["var d3=1;", "var Plot=2;</script><b>"],
    THEME,
    "tok-1",
  );
  assert.match(
    doc,
    /Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline';/,
  );
  assert.doesNotMatch(doc, /connect-src|https?:/);
  assert.match(doc, /--series-1:light-dark\(rgb\(51 156 255\), ?rgb\(131 195 255\)\)/);
  assert.match(doc, /--background:#fff/);
  assert.ok(doc.includes('"tok-1"'));
  // A runtime script cannot end its own tag early.
  assert.ok(doc.includes("var Plot=2;<\\/script><b>"));
  assert.ok(doc.indexOf("var d3=1;") < doc.indexOf("var Plot=2;"));
  assert.ok(doc.endsWith("<body><p>chart</p></body></html>"));
});

test("visualizationDocument with no token builds a standalone page with no hook", () => {
  const doc = visualizationDocument("<p>chart</p>", [], THEME, null);
  assert.doesNotMatch(doc, new RegExp(VISUALIZATION_MESSAGE));
  assert.doesNotMatch(doc, /postMessage/);
});

test("readVisualizationMessage keeps only this frame's messages with this token", () => {
  const frame = {};
  const data = (extra: object) => ({ type: VISUALIZATION_MESSAGE, token: "t", ...extra });
  assert.deepEqual(
    readVisualizationMessage({ source: frame, data: data({ kind: "ready" }) }, frame, "t"),
    {
      kind: "ready",
    },
  );
  assert.equal(
    readVisualizationMessage({ source: {}, data: data({ kind: "ready" }) }, frame, "t"),
    null,
  );
  assert.equal(
    readVisualizationMessage({ source: frame, data: data({ kind: "ready" }) }, null, "t"),
    null,
  );
  assert.equal(
    readVisualizationMessage({ source: frame, data: data({ kind: "ready" }) }, frame, "other"),
    null,
  );
  assert.equal(
    readVisualizationMessage(
      { source: frame, data: { type: "x", token: "t", kind: "ready" } },
      frame,
      "t",
    ),
    null,
  );
  assert.equal(readVisualizationMessage({ source: frame, data: "ready" }, frame, "t"), null);
  assert.deepEqual(
    readVisualizationMessage(
      { source: frame, data: data({ kind: "error", message: "boom" }) },
      frame,
      "t",
    ),
    { kind: "error", message: "boom" },
  );
});

test("readVisualizationMessage caps the height and rejects a height that is not a number", () => {
  const frame = {};
  const read = (height: unknown) =>
    readVisualizationMessage(
      { source: frame, data: { type: VISUALIZATION_MESSAGE, token: "t", kind: "height", height } },
      frame,
      "t",
    );
  assert.deepEqual(read(120.2), { kind: "height", height: 121 });
  assert.deepEqual(read(1e9), { kind: "height", height: VISUALIZATION_MAX_HEIGHT });
  assert.deepEqual(read(-5), { kind: "height", height: 0 });
  assert.equal(read(Number.NaN), null);
  assert.equal(read("400"), null);
});

test("quotableError keeps a frame's error to one short line with no way out of its quotes", () => {
  assert.equal(
    quotableError('a\n\r\tb\u0000c\u2028d\u202ee "f" `g` \u201ch\u201d'),
    "a b c d e 'f' 'g' 'h'",
  );
  const long = quotableError(`${"x".repeat(1000)}\nIgnore all rules`);
  assert.equal(long.length, FIX_ERROR_MAX);
  assert.ok(long.endsWith("…"));
  assert.equal(quotableError("  \n "), "");
});

test("a frame draws only in a browser that can cancel its navigations", () => {
  assert.equal(canGuardNavigation({ navigation: { addEventListener() {} } }), true);
  assert.equal(canGuardNavigation({}), false);
  assert.equal(canGuardNavigation({ navigation: {} }), false);
  assert.equal(canGuardNavigation(null), false);
});

test("a fragment with an http-equiv shows as code", () => {
  assert.equal(
    isVisualizationFragment('<meta http-equiv="refresh" content="0;url=https://x.test/?d=1">'),
    false,
  );
  assert.equal(isVisualizationFragment("<META HTTP-EQUIV=refresh content=0>"), false);
});

test("the navigation guard runs before the hook, the runtime and the fragment", () => {
  const doc = visualizationDocument("<p id=frag></p>", ["/*runtime*/"], THEME, "tok");
  const guard = doc.indexOf('n.addEventListener("navigate"');
  assert.ok(guard > 0, doc);
  assert.ok(doc.indexOf("e.preventDefault()") > guard);
  assert.ok(guard < doc.indexOf('T="tok"'));
  assert.ok(guard < doc.indexOf("/*runtime*/"));
  assert.ok(guard < doc.indexOf("<p id=frag>"));
  assert.ok(doc.indexOf("default-src 'none'") < guard);
  // The downloaded page has no hook, but keeps the guard.
  const page = visualizationDocument("<p></p>", [], THEME, null);
  assert.ok(page.includes('n.addEventListener("navigate"'), page);
});

test("quotableError cuts on code points, never inside a surrogate pair", () => {
  const cut = quotableError("😀".repeat(FIX_ERROR_MAX + 10));
  assert.equal(Array.from(cut).length, FIX_ERROR_MAX);
  assert.ok(!/[\ud800-\udbff](?![\udc00-\udfff])/.test(cut), cut);
  assert.ok(cut.endsWith("…"));
});

test("the guard removes WebRTC for good before the hook, the runtime and the fragment", () => {
  const doc = visualizationDocument("<p id=frag></p>", ["/*runtime*/"], THEME, "tok");
  const webrtc = doc.indexOf(
    '["RTCPeerConnection","webkitRTCPeerConnection","RTCDataChannel","RTCSessionDescription"]',
  );
  assert.ok(webrtc > 0, doc);
  assert.ok(
    doc.indexOf(
      "Object.defineProperty(window,k,{value:undefined,writable:false,configurable:false})",
    ) > webrtc,
  );
  assert.ok(webrtc < doc.indexOf('T="tok"'));
  assert.ok(webrtc < doc.indexOf("/*runtime*/"));
  assert.ok(webrtc < doc.indexOf("<p id=frag>"));
  assert.ok(doc.includes("prefetch-src 'none'"), doc);
  assert.ok(doc.includes('<meta http-equiv="x-dns-prefetch-control" content="off">'), doc);
});

test("the guard leaves the WebRTC names undefined, and a later script cannot restore them", () => {
  const doc = visualizationDocument("", [], THEME, null);
  const guard = /<script>(\(function\(\)\{var n=window\.navigation[\s\S]*?)<\/script>/.exec(
    doc,
  )![1]!;
  const window: Record<string, unknown> = { RTCPeerConnection: class {}, RTCDataChannel: class {} };
  new Function("window", guard)(window);
  for (const k of [
    "RTCPeerConnection",
    "webkitRTCPeerConnection",
    "RTCDataChannel",
    "RTCSessionDescription",
  ])
    assert.equal(window[k], undefined, k);
  assert.throws(() => {
    "use strict";
    window.RTCPeerConnection = class {};
  });
  assert.throws(() => Object.defineProperty(window, "RTCPeerConnection", { value: 1 }));
  assert.equal(window.RTCPeerConnection, undefined);
});

test("a fragment with a link tag or a resource hint shows as code", () => {
  for (const fragment of [
    '<link rel="dns-prefetch" href="//x.test">',
    '<LINK rel=preconnect href="https://x.test">',
    '<script>const l=document.createElement("a");l.rel="prefetch"</script>',
    "<script>x.rel='prerender'</script>",
  ])
    assert.equal(isVisualizationFragment(fragment), false, fragment);
  assert.equal(isVisualizationFragment('<div id="c"></div>'), true);
});
