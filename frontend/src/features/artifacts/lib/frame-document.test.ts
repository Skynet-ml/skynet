import assert from "node:assert/strict";
import { test } from "node:test";

import {
  FRAME_ERROR,
  codeLanguage,
  downloadName,
  frameDocument,
  parseFrameError,
  scriptJson,
} from "./frame-document.ts";
import { BRIDGE_REQUEST } from "./bridge-protocol.ts";

test("embedded JSON cannot close the script tag", () => {
  const json = scriptJson("</script><script>alert(1)</script>");
  assert.ok(!json.includes("</script"));
  assert.equal(JSON.parse(json), "</script><script>alert(1)</script>");
});

test("html runs scripts behind the content policy, which comes first", () => {
  const frame = frameDocument("html", "<!doctype html><html><body>hi</body></html>", "t1");
  assert.ok(frame);
  assert.equal(frame.scripts, true);
  const policy = frame.doc.indexOf("Content-Security-Policy");
  assert.ok(policy > 0 && policy < frame.doc.indexOf("<html>"));
  assert.match(frame.doc, /default-src 'none'/);
  assert.doesNotMatch(frame.doc, /connect-src/);
  // An image URL would carry data out, so images come only from data and blob URLs.
  assert.match(frame.doc, /img-src data: blob:;/);
  assert.doesNotMatch(frame.doc, /https:[;"]/);
  assert.match(frame.doc, /form-action 'none'/);
  assert.match(frame.doc, /base-uri 'none'/);
  assert.ok(frame.doc.endsWith("<html><body>hi</body></html>"));
});

test("svg gets no scripts", () => {
  const frame = frameDocument("svg", "<svg></svg>", "t1");
  assert.equal(frame?.scripts, false);
  assert.ok(frame?.doc.endsWith("<svg></svg>"));
});

test("diagram and react embed their source as escaped JSON", () => {
  const source = "graph TD; A-->B </script>";
  const diagram = frameDocument("diagram", source, "t1")?.doc ?? "";
  assert.ok(diagram.includes("mermaid.render"));
  assert.ok(diagram.includes(scriptJson(source)));
  assert.ok(!diagram.includes("B </script>"));
  const react = frameDocument("react", "export default () => <p>x</p>", "t1")?.doc ?? "";
  assert.ok(react.includes("Babel.transform"));
});

test("every CDN script is pinned and carries its integrity hash", () => {
  const docs = [frameDocument("diagram", "graph TD", "t")?.doc, frameDocument("react", "x", "t")?.doc];
  const tags = docs.join("").match(/<script src=[^>]*>/g) ?? [];
  assert.equal(tags.length, 4);
  for (const tag of tags) {
    assert.match(tag, /src="https:\/\/cdn\.jsdelivr\.net\/npm\/[^"]+@\d+\.\d+\.\d+\//);
    assert.match(tag, /integrity="sha384-[A-Za-z0-9+/]{64}"/);
    assert.match(tag, /crossorigin="anonymous"/);
  }
});

test("frames with scripts get the bridge client, with no token, cookie or API origin", () => {
  for (const kind of ["html", "diagram", "react"] as const) {
    const doc = frameDocument(kind, "x", "t9")?.doc ?? "";
    assert.ok(doc.includes("window.skynet"), kind);
    assert.ok(doc.includes(BRIDGE_REQUEST), kind);
    assert.doesNotMatch(doc, /Authorization|Bearer|document\.cookie|localStorage|skynetml\.com|localhost|\/artifacts\//);
    assert.doesNotMatch(doc, /connect-src/);
  }
  // The client comes before the artifact's own code, so the page can use it at once.
  const html = frameDocument("html", "<p>x</p>", "t9")?.doc ?? "";
  assert.ok(html.indexOf("window.skynet") < html.indexOf("<p>x</p>"));
  assert.doesNotMatch(frameDocument("svg", "<svg></svg>", "t9")?.doc ?? "", /window\.skynet/);
});

test("markdown and code do not draw in a frame", () => {
  assert.equal(frameDocument("markdown", "# x", "t"), null);
  assert.equal(frameDocument("code", "x = 1", "t"), null);
});

test("only this frame's error message is read", () => {
  assert.equal(parseFrameError({ type: FRAME_ERROR, token: "a", message: "boom" }, "a"), "boom");
  assert.equal(parseFrameError({ type: FRAME_ERROR, token: "b", message: "boom" }, "a"), null);
  assert.equal(parseFrameError({ type: "other", token: "a", message: "boom" }, "a"), null);
  assert.equal(parseFrameError("boom", "a"), null);
  assert.equal(parseFrameError(null, "a"), null);
});

test("a download name is safe and has an extension", () => {
  assert.equal(downloadName("Report", "markdown"), "Report.md");
  assert.equal(downloadName("main.py", "code"), "main.py");
  assert.equal(downloadName("a/b:c", "html"), "a-b-c.html");
  assert.equal(downloadName("  ", "svg"), "artifact.svg");
  // A version number in the title is not an extension.
  assert.equal(downloadName("Pricing v2.0", "html"), "Pricing v2.0.html");
  assert.equal(downloadName("Release notes v1.2", "markdown"), "Release notes v1.2.md");
  assert.equal(downloadName("Release notes v1.2", "code"), "Release notes v1.2.txt");
  assert.equal(downloadName("page.html", "html"), "page.html");
  assert.equal(downloadName("Page.HTML", "html"), "Page.HTML");
  assert.equal(downloadName("notes.txt", "markdown"), "notes.txt.md");
});

test("the code view's language comes from the kind or the file name", () => {
  assert.equal(codeLanguage("code", "train.py"), "py");
  assert.equal(codeLanguage("code", "notes"), "text");
  assert.equal(codeLanguage("react", "App"), "tsx");
  assert.equal(codeLanguage("diagram", "Flow"), "text");
});
