import assert from "node:assert/strict";
import { test } from "node:test";
import vm from "node:vm";

import {
  FRAME_ERROR,
  FRAME_LEFT,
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

/** Run a frame's error hook with fake globals, and return its event listeners and posts. */
function runHook(token: string) {
  const doc = frameDocument("html", "", token)?.doc ?? "";
  const hook = /<script>(\(function\(\)\{[\s\S]*?)<\/script>/.exec(doc)?.[1];
  assert.ok(hook);
  const posts: unknown[] = [];
  const on: Record<string, (e: unknown) => void> = {};
  const context = vm.createContext({
    // The hook's objects come from the vm's realm, so the test copies them out.
    parent: { postMessage: (m: unknown) => posts.push(JSON.parse(JSON.stringify(m))) },
    addEventListener: (type: string, fn: (e: unknown) => void) => (on[type] = fn),
  });
  context.window = context;
  vm.runInContext(hook, context);
  return { context, on, posts };
}

test("the error hook posts through the parent it kept, also when the artifact replaces it", () => {
  const { context, on, posts } = runHook("t1");
  const stolen: unknown[] = [];
  context.parent = { postMessage: (m: unknown) => stolen.push(m) };
  on.error?.({ message: "boom" });
  on.unhandledrejection?.({ reason: { message: "late" } });
  on.pagehide?.({});
  assert.deepEqual(posts, [
    { type: FRAME_ERROR, token: "t1", message: "boom" },
    { type: FRAME_ERROR, token: "t1", message: "late" },
    { type: FRAME_LEFT, token: "t1" },
  ]);
  assert.deepEqual(stolen, []);
});

test("an error with no text posts an empty message, not \"undefined\"", () => {
  const { on, posts } = runHook("t1");
  on.error?.({ message: "" });
  on.unhandledrejection?.({ reason: undefined });
  assert.deepEqual(posts, [
    { type: FRAME_ERROR, token: "t1", message: "" },
    { type: FRAME_ERROR, token: "t1", message: "" },
  ]);
  // The host shows its own translated text for an empty message.
  assert.equal(parseFrameError({ type: FRAME_ERROR, token: "a", message: "" }, "a"), "");
});

test("a same-page link scrolls in the frame and does not move the frame to another page", () => {
  const { context, on } = runHook("t1");
  const scrolled: string[] = [];
  const element = (id: string) => ({ scrollIntoView: () => scrolled.push(id) });
  context.document = { getElementById: (id: string) => (id === "a b" || id === "top" ? element(id) : null) };
  context.scrollTo = (x: number, y: number) => scrolled.push(`top:${x},${y}`);
  const click = (href: string | null) => {
    let prevented = false;
    const link = { getAttribute: (name: string) => (name === "href" ? href : null) };
    on.click?.({
      target: { closest: (selector: string) => (href !== null && selector.includes("[href]") ? link : null) },
      preventDefault: () => (prevented = true),
    });
    return prevented;
  };
  assert.equal(click("#a%20b"), true);
  assert.equal(click("#"), true);
  assert.equal(click("#top"), true);
  assert.equal(click("#missing"), true);
  // A link to another page keeps its default, so the frame's leave check still sees it.
  assert.equal(click("https://example.test/#a"), false);
  assert.equal(click(null), false);
  assert.deepEqual(scrolled, ["a b", "top:0,0", "top"]);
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
