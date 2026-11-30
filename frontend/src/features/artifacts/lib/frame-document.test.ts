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
});

test("the code view's language comes from the kind or the file name", () => {
  assert.equal(codeLanguage("code", "train.py"), "py");
  assert.equal(codeLanguage("code", "notes"), "text");
  assert.equal(codeLanguage("react", "App"), "tsx");
  assert.equal(codeLanguage("diagram", "Flow"), "text");
});
