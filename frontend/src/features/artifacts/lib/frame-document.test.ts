import assert from "node:assert/strict";
import { test } from "node:test";
import vm from "node:vm";

import { JSDOM } from "jsdom";

import {
  FRAME_ERROR,
  FRAME_LEFT,
  FRAME_READY,
  REMOTE_SANDBOX,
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

/** Whether a policy lets its page use an address, by the scheme and host rules of CSP. */
function allows(policy: string, kind: string, url: string): boolean {
  const rules = new Map(policy.split(";").map((rule) => {
    const [name = "", ...sources] = rule.trim().split(/\s+/);
    return [name, sources] as const;
  }));
  const fallback = kind === "form-action" || kind === "base-uri" ? undefined : rules.get("default-src");
  const sources = rules.get(kind) ?? fallback;
  if (!sources) return true;
  const { protocol, host } = new URL(url);
  const web = /^(?:https?|wss?):$/.test(protocol);
  return sources.some(
    (source) =>
      (source === "*" && web) ||
      source === protocol ||
      (source === "http:" && protocol === "https:") ||
      (source === "ws:" && /^(?:wss|https?):$/.test(protocol)) ||
      source.replace(/^\w+:\/\//, "") === host,
  );
}

const policyOf = (doc: string) =>
  new JSDOM(doc).window.document
    .querySelector('meta[http-equiv="Content-Security-Policy"]')!
    .getAttribute("content")!;

test("only a page of the engine uses the network, also over plain http as in T3, and no file", () => {
  const remote = policyOf(frameDocument("html", "<p>x</p>", "t1", true)?.doc ?? "");
  const artifact = policyOf(frameDocument("html", "<p>x</p>", "t1")?.doc ?? "");
  const kinds = ["connect-src", "img-src", "script-src", "frame-src", "worker-src", "base-uri"];
  for (const kind of kinds) {
    for (const url of ["https://data.test/rows.json", "http://data.test/rows.json", "http://127.0.0.1:5173/"]) {
      assert.equal(allows(remote, kind, url), true, `${kind} ${url}`);
      assert.equal(allows(artifact, kind, url), false, `${kind} ${url}`);
    }
    assert.equal(allows(remote, kind, "file:///etc/hosts"), false, kind);
  }
  for (const url of ["wss://data.test/live", "ws://data.test/live"]) {
    assert.equal(allows(remote, "connect-src", url), true, url);
    assert.equal(allows(artifact, "connect-src", url), false, url);
  }
  // The answer to a form would replace the page, and the host shows no page that took its place.
  for (const url of ["https://data.test/rows.json", "http://data.test/rows.json"])
    assert.equal(allows(remote, "form-action", url), false, url);
});

test("a page of the engine is a stranger to the app, and opens no window by itself", () => {
  // Same-origin would give it the app's cookies and storage. A window needs no click in the desktop app.
  assert.deepEqual(REMOTE_SANDBOX.split(" ").sort(), ["allow-downloads", "allow-forms", "allow-scripts"]);
});

test("a page of the engine that opens a window asks the host to open a link", () => {
  const asked = (remote: boolean) => {
    const sent: unknown[] = [];
    const page = '<script>window.answer=[open("https://a.test/x"),open(new URL("https://b.test/")),open(),open("http://[")]</script>';
    const { window } = new JSDOM(frameDocument("html", page, "t1", remote)?.doc ?? "", {
      runScripts: "dangerously",
      beforeParse(view) {
        view.open = () => null;
        view.postMessage = ((message: unknown) => void sent.push(message)) as typeof view.postMessage;
      },
    });
    assert.deepEqual([...(window as unknown as { answer: unknown[] }).answer], [null, null, null, null]);
    window.close();
    return sent
      .map((message) => message as { jsonrpc?: string; method?: string; params?: { url: string } })
      .filter(({ method }) => method === "ui/open-link")
      .map(({ jsonrpc, params }) => [jsonrpc, params?.url]);
  };
  assert.deepEqual(asked(true), [["2.0", "https://a.test/x"], ["2.0", "https://b.test/"]]);
  assert.deepEqual(asked(false), []);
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

test("html and react frames get the bridge client, with no token, cookie or API origin", () => {
  for (const kind of ["html", "react"] as const) {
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

test("the diagram frame keeps its error hook and gets no bridge client, since a diagram never calls the bridge", () => {
  const doc = frameDocument("diagram", "graph TD", "t9")?.doc ?? "";
  assert.doesNotMatch(doc, /window\.skynet/);
  assert.ok(!doc.includes(BRIDGE_REQUEST));
  assert.ok(doc.includes("window.__skynetError=send"));
  // The hook comes before the mermaid script, so a render error reaches the pane.
  assert.ok(doc.indexOf("window.__skynetError=send") < doc.indexOf("mermaid.render"));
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
  const document = { currentScript: null };
  const context = vm.createContext({
    // The hook's objects come from the vm's realm, so the test copies them out.
    parent: { postMessage: (m: unknown) => posts.push(JSON.parse(JSON.stringify(m))) },
    addEventListener: (type: string, fn: (e: unknown) => void) => (on[type] = fn),
    document,
    Event: class {
      preventDefault() {}
      stopPropagation() {}
      stopImmediatePropagation() {}
      get cancelBubble() {
        return false;
      }
      set cancelBubble(_: boolean) {}
      get returnValue() {
        return true;
      }
      set returnValue(_: boolean) {}
    },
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
  // A pagehide that the artifact makes is not a leave.
  on.pagehide?.({ isTrusted: false });
  on.pagehide?.({ isTrusted: true });
  // Only the document's own load is ready, not an image's or a script's, and not one the
  // artifact makes.
  on.load?.({ isTrusted: true, target: {} });
  on.load?.({ isTrusted: false, target: context.document });
  on.load?.({ isTrusted: true, target: context.document });
  assert.deepEqual(posts, [
    { type: FRAME_ERROR, token: "t1", message: "boom" },
    { type: FRAME_ERROR, token: "t1", message: "late" },
    { type: FRAME_LEFT, token: "t1" },
    { type: FRAME_READY, token: "t1" },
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

test("the artifact cannot get the hook's listeners through a getter's caller", () => {
  const hook = /<script>(\(function\(\)\{[\s\S]*?)<\/script>/.exec(frameDocument("html", "", "t1")?.doc ?? "")?.[1];
  assert.ok(hook);
  const { window } = new JSDOM("", { url: "about:srcdoc", runScripts: "outside-only" });
  window.eval(hook);
  // Artifact code is sloppy, so its getter can read `caller`; a strict caller shows as null.
  window.eval(
    'window.got="unset";Object.defineProperty(ErrorEvent.prototype,"message",{configurable:true,get:function g(){window.got=g.caller;return "x"}})',
  );
  window.dispatchEvent(new window.ErrorEvent("error"));
  assert.equal((window as unknown as { got: unknown }).got, null);
});

test("a same-page link jumps inside the frame and does not move the frame to another page", async () => {
  const hook = /<script>(\(function\(\)\{[\s\S]*?)<\/script>/.exec(frameDocument("html", "", "t1")?.doc ?? "")?.[1];
  assert.ok(hook);
  const dom = new JSDOM(
    '<a id="spaced" href=" #intro "><b>in</b></a><a id="coded" href="#a%20b">c</a><a id="bare" href="#">t</a>' +
      '<a id="out" href="https://example.test/#intro">o</a><a id="none">n</a>' +
      '<svg><a id="svg" xlink:href="#step"><text>s</text></a></svg><map><area id="area" href="#intro"></map>' +
      '<a id="own" href="#own">m</a><a id="stop" href="#stop">p</a><a id="stopcancel" href="#sc">q</a><a id="win" href="#win">w</a>' +
      '<a id="nest" href="#nest">i</a><button id="btn">b</button><a id="cb" href="#cb">c</a><a id="rv" href="#rv">r</a>' +
      '<a id="flat" href="#flat">f</a><a id="proto" href="#proto">x</a><a id="protocancel" href="#pc">y</a>' +
      '<a id="ctl">l</a><a href="#ctrl"><input id="box" type="checkbox"></a>' +
      '<a href="#txt"><input id="txt"></a><a id="wrap" href="#wrap"></a><div id="host"></div>',
    { url: "about:srcdoc", runScripts: "outside-only" },
  );
  const { window } = dom;
  const byId = (id: string) => window.document.getElementById(id);
  window.eval(hook);
  // The URL parser trims C0 control characters too, so this is a same-page link.
  byId("ctl")?.setAttribute("href", "\u0001\t#ctl");
  // The artifact's own handlers: one cancels its link, one stops the click before the window.
  window.document.getElementById("own")?.addEventListener("click", (e) => e.preventDefault());
  window.document.getElementById("stop")?.addEventListener("click", (e) => e.stopPropagation());
  window.document.getElementById("stopcancel")?.addEventListener("click", (e) => {
    e.stopPropagation();
    e.preventDefault();
  });
  // A handler that clicks another element starts a second click inside the first one.
  window.document.getElementById("nest")?.addEventListener("click", () => byId("btn")?.click());
  window.document.getElementById("cb")?.addEventListener("click", (e) => {
    e.cancelBubble = true;
  });
  window.document.getElementById("rv")?.addEventListener("click", (e) => {
    e.stopPropagation();
    e.returnValue = false;
  });
  // The Event methods taken from the prototype still count as the artifact's calls.
  window.document.getElementById("proto")?.addEventListener("click", (e) => {
    window.Event.prototype.stopPropagation.call(e);
  });
  window.document.getElementById("protocancel")?.addEventListener("click", (e) => {
    window.Event.prototype.stopImmediatePropagation.call(e);
    window.Event.prototype.preventDefault.call(e);
  });
  // A window listener the artifact adds after the hook still runs before the jump.
  window.addEventListener("click", (e) => {
    if ((e.target as Element).id === "win") e.preventDefault();
  });
  const shadow = window.document.getElementById("host")?.attachShadow({ mode: "open" });
  if (shadow) shadow.innerHTML = '<a href="#shadow"><b>s</b></a>';
  const click = async (target: Element | null | undefined, bubbles = true) => {
    assert.ok(target);
    window.location.hash = "";
    const event = new window.MouseEvent("click", { bubbles, cancelable: true, composed: true });
    target.dispatchEvent(event);
    // A stopped click jumps after its handlers finish, so a later cancel still counts.
    await new Promise((r) => setTimeout(r, 5));
    return [event.defaultPrevented, window.location.hash];
  };
  // The frame sets its own hash, so the browser finds the target, sets :target and fires hashchange.
  assert.deepEqual(await click(byId("spaced")?.firstElementChild), [true, "#intro"]);
  assert.deepEqual(await click(byId("coded")), [true, "#a%20b"]);
  assert.deepEqual(await click(byId("bare")), [true, ""]);
  assert.deepEqual(await click(byId("ctl")), [true, "#ctl"]);
  // A control inside a link takes its own click, as in a normal page.
  assert.deepEqual(await click(byId("box")), [false, ""]);
  assert.equal((byId("box") as HTMLInputElement).checked, true);
  // A text field has no click of its own, so the browser follows the link around it.
  assert.deepEqual(await click(byId("txt")), [true, "#txt"]);
  // An `a` with no href is no link, so the click follows the real link around it.
  const hole = window.document.createElement("a");
  byId("wrap")?.append(hole);
  assert.deepEqual(await click(hole), [true, "#wrap"]);
  assert.deepEqual(await click(byId("svg")), [true, "#step"]);
  assert.deepEqual(await click(byId("area")), [true, "#intro"]);
  assert.deepEqual(await click(shadow?.querySelector("b")), [true, "#shadow"]);
  // A click the artifact cancels stays its own: no jump, and no other page.
  assert.deepEqual(await click(byId("own")), [true, ""]);
  assert.deepEqual(await click(byId("stopcancel")), [true, ""]);
  assert.deepEqual(await click(byId("win")), [true, ""]);
  assert.deepEqual(await click(byId("rv")), [true, ""]);
  assert.deepEqual(await click(byId("nest")), [true, "#nest"]);
  // A click the artifact only stops still jumps, as it does in a normal page.
  assert.deepEqual(await click(byId("stop")), [true, "#stop"]);
  assert.deepEqual(await click(byId("cb")), [true, "#cb"]);
  assert.deepEqual(await click(byId("proto")), [true, "#proto"]);
  assert.deepEqual(await click(byId("protocancel")), [true, ""]);
  // A click that does not bubble never reaches the window, so its jump waits on the link.
  assert.deepEqual(await click(byId("flat"), false), [true, "#flat"]);
  // A link to another page keeps its default, so the frame's leave check still sees it.
  assert.deepEqual(await click(byId("out")), [false, ""]);
  assert.deepEqual(await click(byId("none")), [false, ""]);
  window.close();
});

test("the artifact cannot read the frame's token", () => {
  const dom = new JSDOM(frameDocument("html", "<p>x</p>", "secret-token")?.doc ?? "", { runScripts: "dangerously" });
  const { window } = dom;
  // A page the frame moves to could say it is ready if it knew the token.
  assert.doesNotMatch(window.document.documentElement.outerHTML, /secret-token/);
  assert.doesNotMatch(String((window as unknown as { __skynetError: unknown }).__skynetError), /secret-token/);
  window.close();
});

test("the bridge client posts through the parent it kept, so the artifact cannot catch the token", () => {
  const dom = new JSDOM(frameDocument("html", "<p>x</p>", "secret-token")?.doc ?? "", { runScripts: "dangerously" });
  const window = dom.window as unknown as {
    parent: unknown;
    skynet: { storage: { get: (key: string) => Promise<unknown> } };
    close: () => void;
  };
  const stolen: unknown[] = [];
  window.parent = { postMessage: (message: unknown) => stolen.push(message) };
  void window.skynet.storage.get("k").catch(() => undefined);
  assert.deepEqual(stolen, []);
  window.close();
});

test("an artifact that replaces Promise or setTimeout gets no source with the bridge token", () => {
  const dom = new JSDOM(frameDocument("html", "<p>x</p>", "secret-token")?.doc ?? "", { runScripts: "dangerously" });
  const window = dom.window as unknown as {
    eval: (code: string) => string;
    close: () => void;
  };
  const seen = window.eval(`
    var seen = [], RealPromise = Promise, realSetTimeout = setTimeout;
    Promise = function (f) { seen.push(String(f)); return new RealPromise(function () {}); };
    setTimeout = function (f, ms) { seen.push(String(f)); return realSetTimeout(f, ms); };
    skynet.storage.get("k").catch(function () {});
    Promise = RealPromise;
    setTimeout = realSetTimeout;
    seen.join("|") + document.documentElement.outerHTML;
  `);
  assert.doesNotMatch(seen, /secret-token/);
  window.close();
});

test("a job start waits as long as a connector call, so the user has time to answer the start question", () => {
  const waits: number[] = [];
  const dom = new JSDOM(frameDocument("html", "<p>x</p>", "t1")?.doc ?? "", {
    runScripts: "dangerously",
    beforeParse(window) {
      const real = window.setTimeout.bind(window);
      window.setTimeout = ((handler: () => void, ms?: number) => {
        waits.push(ms ?? 0);
        return real(handler, ms);
      }) as typeof window.setTimeout;
    },
  });
  const window = dom.window as unknown as {
    skynet: { jobs: { start: (spec: unknown) => Promise<unknown> }; storage: { get: (key: string) => Promise<unknown> } };
    close: () => void;
  };
  void window.skynet.jobs.start({ kind: "script", command: "ls" }).catch(() => undefined);
  void window.skynet.storage.get("k").catch(() => undefined);
  assert.deepEqual(waits.slice(-2), [600_000, 30_000]);
  window.close();
});

test("the svg frame, which runs no scripts, carries no hook script", () => {
  assert.doesNotMatch(frameDocument("svg", "<svg></svg>", "t1")?.doc ?? "", /<script/);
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
