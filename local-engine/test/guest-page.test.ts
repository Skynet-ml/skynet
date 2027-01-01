/** The page of a guest link and the page of a pair link, from a real server. The guest's stream comes from a fake server with a real chat. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";
import { applyEvent, applyHistory, filesProblem, initialGuestState, messagesOutsideChat, readEntry } from "../guest/state.ts";
import { T3Connection } from "../src/connection.ts";
import { ORCHESTRATION, id } from "../src/t3.ts";
import * as Schema from "effect/Schema";
import { OrchestrationV2GetTurnItemResult } from "@t3tools/contracts/orchestrationV2";
import { GuestStreamEvent } from "@t3tools/contracts/guestStream";
import { markdownDestinationHostPath } from "@t3tools/shared/markdownLinks";
import { chatMarkdownImageSources } from "@t3tools/shared/markdownPipeline";
import { fromT3, serverWithPages } from "./harness.ts";

const { JSDOM } = fromT3("jsdom", "lib/api.js");

let run: Awaited<ReturnType<typeof startTurnsChat>>;
let client: string;
let snapshot: Awaited<ReturnType<typeof snapshotOf>>;
const windows: Array<{ close: () => void }> = [];
before(async () => {
  const entry = await serverWithPages();
  client = join(dirname(entry), "client");
  run = await startTurnsChat({ entry });
  const chat = await run.open("followed", "full-access");
  await chat.send("[[say:REPLY]] [[tool:Read a file]]");
  await chat.ends(1);
  snapshot = await snapshotOf("followed");
});
after(async () => {
  for (const window of windows) window.close();
  await run?.close();
});

const get = (path: string) => fetch(new URL(path, run.sidecar.httpBaseUrl));

test("the real server sends Skynet's page for a guest link and for a pair link, without an account", { timeout: 60_000 }, async () => {
  for (const [path, script] of [["/guest", "skynet-guest"], ["/guest?share=s1", "skynet-guest"], ["/pair", "skynet-pair"], ["/browser/", "skynet-browser"], ["/", "skynet-home"], ["/other", "skynet-home"]] as const) {
    const response = await get(path);
    assert.equal(response.status, 200, path);
    assert.match(response.headers.get("content-type")!, /text\/html/);
    const html = await response.text();
    assert.ok(html.includes(`/${script}.js`), path);
    assert.doesNotMatch(html, /\{\{|\{term\./);
  }
  for (const [file, type] of [["/skynet-guest.js", /javascript/], ["/skynet-pair.js", /javascript/], ["/skynet-browser.js", /javascript/], ["/skynet.css", /css/], ["/skynet.png", /png/]] as const) {
    const response = await get(file);
    assert.equal(response.status, 200, file);
    assert.match(response.headers.get("content-type")!, type);
  }
});

test("the real server refuses a made-up link with the reason that the page knows", { timeout: 60_000 }, async () => {
  const response = await fetch(new URL("/api/guest/redeem", run.sidecar.httpBaseUrl), {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ credential: "made-up.signature", name: "Dana" }),
  });
  assert.equal(response.status, 403);
  assert.equal(((await response.json()) as { reason: string }).reason, "invalid");
});

const encode = Schema.encodeUnknownSync(Schema.toCodecJson(GuestStreamEvent));
const view = (messages: ReadonlyArray<object> = [], shareId = "s1") => ({
  type: "view",
  view: { shareId, title: "My chat", guestName: "Dana", expiresAt: new Date(Date.now() + 3 * 3_600_000).toISOString(), messages, model: { driver: null, name: "Model One" } },
});
const MARKDOWN = `**Bold** and [a link](https://example.invalid/x), [no script](javascript:bad()), \`<b>code</b>\` <script>bad()</script>

- one
  - inside
- two

| A | B |
| - | - |
| 1 | 2 |

\`\`\`ts
const a = "**raw**";
\`\`\`

![plot](/tmp/plot.png) ![web](https://example.invalid/p.png)`;
const proposed = (status: string) => ({ id: "m1", text: "Please add a test", status, submittedAt: new Date().toISOString() });

async function snapshotOf(chatId: string) {
  const real = await T3Connection.connect({ httpBaseUrl: run.sidecar.httpBaseUrl, credential: run.sidecar.bootstrapToken });
  try {
    const projection = await real.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId) });
    return { type: "thread", item: { kind: "snapshot", snapshotSequence: 1, projection } };
  } finally {
    await real.close();
  }
}

/** The built page in a browser of jsdom, with a fake server for its requests. */
function openPage(page: "guest" | "pair" | "browser", address: string, answers: (url: string, init?: RequestInit) => Response | Promise<Response> = () => new Response(null, { status: 204 }), language = "en") {
  const requests: Array<{ url: string; init: RequestInit | undefined }> = [];
  const sources: Array<{ url: string; readyState: number; listeners: Map<string, (event: unknown) => void>; close: () => void }> = [];
  const html = readFileSync(join(client, page, "index.html"), "utf8").replace(/<script type="module".*<\/script>/, "");
  const dom = new JSDOM(html, {
    url: address, runScripts: "outside-only", pretendToBeVisual: true,
    beforeParse(window: any) {
      Object.defineProperty(window.navigator, "languages", { value: [language] });
      Object.assign(window, { TextEncoder, TextDecoder, structuredClone, Response, AbortSignal, scrollTo() {}, scrollBy() {}, matchMedia: () => ({ matches: false }) });
      window.fetch = async (url: string, init?: RequestInit) => { requests.push({ url, init }); return answers(url, init); };
      window.EventSource = class {
        static CLOSED = 2;
        readyState = 1;
        listeners = new Map<string, (event: unknown) => void>();
        url: string;
        constructor(url: string) { this.url = url; sources.push(this); }
        addEventListener(name: string, listener: (event: unknown) => void) { this.listeners.set(name, listener); }
        close() { this.readyState = 2; }
      };
    },
  });
  dom.window.eval(`(() => {${readFileSync(join(client, `skynet-${page}.js`), "utf8")}})()`);
  windows.push(dom.window);
  const { document } = dom.window;
  return {
    window: dom.window, document, requests, sources,
    text: () => document.body.textContent as string,
    emit: (event: unknown) => sources.at(-1)!.listeners.get("message")!({ data: JSON.stringify(encode(event)) }),
    settle: () => new Promise((resolve) => setTimeout(resolve, 20)),
  };
}

test("a guest gives a name, follows the chat and proposes a message", { timeout: 90_000 }, async () => {
  // The chat is real. Only the words of the reply change, because the fake CLI cannot say these.
  for (const row of snapshot.item.projection.visibleTurnItems) {
    if (row.item.type === "assistant_message") Object.assign(row.item, { text: MARKDOWN });
  }

  const page = openPage("guest", "https://host.invalid/guest#s1.signature", (url) => (url.includes("/session") ? new Response("{}", { status: 403 }) : new Response(null, { status: 204 })));
  // The secret leaves the address before the first request.
  assert.equal(page.window.location.href, "https://host.invalid/guest?share=s1");
  await page.settle();
  assert.ok(!page.requests.some(({ url }) => url.includes("redeem")), "opening the page must not use the link");
  const submit = (form: any) => form.dispatchEvent(new page.window.Event("submit", { cancelable: true, bubbles: true }));
  page.document.querySelector("#name").value = " Dana ";
  submit(page.document.querySelector("form"));
  await page.settle();
  const redeem = page.requests.find(({ url }) => url === "/api/guest/redeem")!;
  assert.deepEqual(JSON.parse(redeem.init!.body as string), { credential: "s1.signature", name: "Dana" });
  assert.equal(page.sources[0]!.url, "/api/guest/stream?share=s1");

  page.emit(view());
  page.emit(snapshot);
  assert.match(page.text(), /My chat/);
  assert.match(page.text(), /You are Dana/);
  assert.equal(page.document.querySelector(".agent strong").textContent, "Bold");
  const link = page.document.querySelector(".agent a");
  assert.deepEqual([link.href, link.rel], ["https://example.invalid/x", "noopener noreferrer"]);
  const shown = page.document.querySelector(".agent");
  assert.equal(shown.querySelector("script, b"), null);
  assert.ok(![...shown.querySelectorAll("a")].some((anchor: any) => /^javascript/i.test(anchor.href)));
  assert.equal(shown.querySelector("li li").textContent, "inside");
  assert.deepEqual([...shown.querySelectorAll("th, td")].map((cell: any) => cell.textContent), ["A", "B", "1", "2"]);
  assert.equal(shown.querySelector("pre").textContent, 'const a = "**raw**";');
  // A picture on the owner's computer comes through the link. A picture on the web stays a link.
  assert.deepEqual([...shown.querySelectorAll("img")].map((image: any) => image.getAttribute("src")), ["/api/guest/media?share=s1&path=%2Ftmp%2Fplot.png"]);
  assert.match(page.text(), /Read a file/);

  const box = page.document.querySelector("textarea");
  box.value = "Please add a test";
  box.dispatchEvent(new page.window.Event("input"));
  submit(page.document.querySelector(".composer"));
  await page.settle();
  const message = page.requests.find(({ url }) => url === "/api/guest/messages?share=s1")!;
  assert.deepEqual(JSON.parse(message.init!.body as string), { shareId: "s1", text: "Please add a test" });
  assert.equal(box.value, "");
  const rows = [...page.document.querySelectorAll(".agent")];
  page.emit(view([proposed("pending")]));
  assert.match(page.text(), /Please add a test.*Waits for approval/);
  assert.deepEqual([...page.document.querySelectorAll(".agent")], rows, "a row that did not change keeps its element");
  page.emit(view([proposed("dismissed")]));
  assert.match(page.text(), /Not approved/);

  page.emit({ type: "ended" });
  assert.match(page.text(), /The shared chat ended/);
  assert.equal(page.sources[0]!.readyState, 2);
  assert.equal(page.document.querySelector("textarea"), null);
});

test("a step shows a long output and the live output of a command when the guest opens it", { timeout: 30_000 }, async () => {
  const base = snapshot.item.projection.visibleTurnItems.find(({ item }) => item.type === "assistant_message")!;
  const command = (itemId: string, more: object) => {
    const { text: _text, attachments: _attachments, streaming: _streaming, ...shared } = base.item as Record<string, unknown>;
    return { ...base, item: { ...shared, id: itemId, type: "command_execution", input: "make", ...more } };
  };
  const long = command("long", { status: "completed", outputOmitted: true });
  const live = command("live", { status: "running" });
  const rows = { ...snapshot, item: { ...snapshot.item, projection: { ...snapshot.item.projection, visibleTurnItems: [long, live] } } };
  let fails = true;
  const page = openPage("guest", "https://host.invalid/guest?share=s1", () => {
    if (fails) return new Response("{}", { status: 503 });
    const full = Schema.encodeUnknownSync(Schema.toCodecJson(OrchestrationV2GetTurnItemResult))({ item: { ...long.item, outputOmitted: undefined, output: "all of it" } });
    return new Response(JSON.stringify(full));
  });
  page.emit(view());
  page.emit(rows);
  const [first, second] = page.document.querySelectorAll("details.step");
  const toggle = async (step: any, open: boolean) => { step.open = open; await page.settle(); };
  await toggle(first, true);
  assert.match(first.textContent, /The output did not load/);
  fails = false;
  await toggle(first, false);
  await toggle(first, true);
  assert.equal(page.requests.at(-1)!.url, "/api/guest/item?share=s1&item=long");
  assert.match(first.textContent, /all of it/);

  await toggle(second, true);
  const source = page.sources.at(-1)!;
  assert.equal(source.url, "/api/guest/command-output?share=s1&item=live");
  const frame = (kind: string, text: string, running = true) => source.listeners.get("message")!({ data: JSON.stringify({ kind, text, truncated: false, running }) });
  frame("replace", "one ");
  frame("append", "two");
  assert.match(second.textContent, /\$ make\none two/);
  await toggle(second, false);
  assert.equal(source.readyState, 2);

  // A new state of the command replaces its open row: one stream stays, and none when the row leaves.
  const outputs = () => page.sources.filter(({ url, readyState }) => url.includes("command-output") && readyState !== 2).length;
  const send = (...items: ReadonlyArray<unknown>) => page.sources[0]!.listeners.get("message")!({
    data: JSON.stringify(encode({ ...snapshot, item: { ...snapshot.item, projection: { ...snapshot.item.projection, visibleTurnItems: items } } })),
  });
  await toggle(second, true);
  assert.equal(outputs(), 1);
  send(long, command("live", { status: "running", title: "Build" }));
  await page.settle();
  assert.equal(second.isConnected, false);
  assert.equal(outputs(), 1);
  send(long);
  await page.settle();
  assert.equal(outputs(), 0);
});

test("a break of the tunnel does not stop the live output of an open step", { timeout: 30_000 }, async () => {
  const base = snapshot.item.projection.visibleTurnItems.find(({ item }) => item.type === "assistant_message")!;
  const { text: _text, attachments: _attachments, streaming: _streaming, ...shared } = base.item as Record<string, unknown>;
  const live = { ...base, item: { ...shared, id: "live", type: "command_execution", input: "make", status: "running" } };
  const rows = (...items: ReadonlyArray<unknown>) => ({ ...snapshot, item: { ...snapshot.item, projection: { ...snapshot.item.projection, visibleTurnItems: items } } });
  let status = 502;
  const page = openPage("guest", "https://host.invalid/guest?share=s1", () => new Response(null, { status }));
  const waits: Array<() => void> = [];
  const real = page.window.setTimeout.bind(page.window);
  page.window.setTimeout = (run: () => void, ms: number) => (ms === 3_000 ? waits.push(run) : real(run, ms));
  page.emit(view());
  page.emit(rows(live));
  const step = page.document.querySelector("details.step");
  const toggle = async (open: boolean) => { step.open = open; await page.settle(); };
  const outputs = () => page.sources.filter(({ url }) => url.includes("command-output"));
  const breaks = async () => {
    const source = outputs().at(-1)!;
    source.readyState = 2;
    source.listeners.get("error")!({});
    await page.settle();
  };
  const wait = () => { for (const run of waits.splice(0)) run(); };
  const frame = (kind: string, text: string) => outputs().at(-1)!.listeners.get("message")!({ data: JSON.stringify({ kind, text, truncated: false, running: true }) });

  await toggle(true);
  frame("replace", "one ");
  for (const answer of [502, 204]) {
    status = answer;
    const before = outputs().length;
    await breaks();
    wait();
    assert.equal(outputs().length, before + 1, `connects again after ${answer}`);
    assert.match(step.textContent, /one /, "the last output stays until the new one is there");
  }
  frame("replace", "one two");
  assert.match(step.textContent, /\$ make\none two$/);

  // A lost connection that the browser opens again by itself needs no second one.
  outputs().at(-1)!.listeners.get("error")!({});
  await page.settle();
  assert.equal(waits.length, 0);

  // The step closes and opens during the wait: one stream.
  await breaks();
  await toggle(false);
  await toggle(true);
  let count = outputs().length;
  wait();
  assert.equal(outputs().length, count);

  // T3 refuses the guest.
  status = 403;
  await breaks();
  assert.equal(waits.length, 0);

  // The row leaves during the wait.
  status = 204;
  await toggle(false);
  await toggle(true);
  await breaks();
  assert.equal(waits.length, 1);
  count = outputs().length;
  page.sources[0]!.listeners.get("message")!({ data: JSON.stringify(encode(rows())) });
  wait();
  assert.equal(outputs().length, count);
});

test("pictures and links with spaces, brackets and encoded characters keep their full address", { timeout: 30_000 }, () => {
  const base = snapshot.item.projection.visibleTurnItems.find(({ item }) => item.type === "assistant_message")!;
  const shown = (text: string) => {
    const page = openPage("guest", "https://host.invalid/guest?share=s1");
    page.emit(view());
    page.emit({ ...snapshot, item: { ...snapshot.item, projection: { ...snapshot.item.projection, visibleTurnItems: [{ ...base, item: { ...base.item, text } }] } } });
    return page.document.querySelector(".agent");
  };
  const pictures = [
    ["/tmp/my%20plot.png", "/tmp/my plot.png"],
    ["</tmp/my plot (1).png>", "/tmp/my plot (1).png"],
    ["</tmp/a\\<b\\>.png>", "/tmp/a<b>.png"],
    ["/tmp/plot_(1).png", "/tmp/plot_(1).png"],
    ["file:///tmp/my%20plot.png", "/tmp/my plot.png"],
    ["file:///C:/work/plot.png", "C:/work/plot.png"],
    ["/tmp/plot.png?v=2#top", "/tmp/plot.png"],
  ] as const;
  for (const [target, path] of pictures) {
    const text = `![plot](${target}) end`;
    // The server gives only a picture that T3's own parser finds in the reply.
    assert.deepEqual(chatMarkdownImageSources(text).map(markdownDestinationHostPath), [path], target);
    const agent = shown(text);
    assert.equal(new URL(agent.querySelector("img")?.getAttribute("src") ?? "", "https://host.invalid").searchParams.get("path"), path, target);
    assert.equal(agent.textContent.trim(), "end", target);
  }
  const wiki = "https://example.invalid/wiki/A_(b)";
  for (const [text, words] of [[`See [it](${wiki}) now`, "See it now"], [`See [it](<${wiki}> "Title") now`, "See it now"], [`See (${wiki}) now`, `See (${wiki}) now`]] as const) {
    const agent = shown(text);
    assert.equal(agent.querySelector("a")?.getAttribute("href"), wiki, text);
    assert.equal(agent.textContent, words);
  }
  // The text comes from others, so no text may hold the page for long.
  const started = performance.now();
  for (const part of ["[a](", "[a](<", "[a](b(", "https://", "https://a(", "(", "[a](()"]) shown(part.repeat(20_000 / part.length));
  assert.ok(performance.now() - started < 10_000, `${performance.now() - started} ms`);
});

test("a drawn page that leaves the chat also leaves its listener", { timeout: 30_000 }, () => {
  const base = snapshot.item.projection.visibleTurnItems.find(({ item }) => item.type === "assistant_message")!;
  const drawn = { ...base, item: { ...base.item, type: "dynamic_tool", toolName: "mcp__t3-code__html_render", input: {}, output: { structuredContent: { htmlRender: { attachmentId: "page", title: "Chart", height: 200 } } } } };
  const page = openPage("guest", "https://host.invalid/guest?share=s1");
  const listeners = new Set<unknown>();
  const { addEventListener, removeEventListener } = page.window;
  page.window.addEventListener = (type: string, listener: unknown, ...rest: unknown[]) => (type === "message" && listeners.add(listener), (addEventListener as any).call(page.window, type, listener, ...rest));
  page.window.removeEventListener = (type: string, listener: unknown, ...rest: unknown[]) => (type === "message" && listeners.delete(listener), (removeEventListener as any).call(page.window, type, listener, ...rest));
  const show = (rows: unknown[]) => page.emit({ ...snapshot, item: { ...snapshot.item, projection: { ...snapshot.item.projection, visibleTurnItems: rows } } });
  page.emit(view());
  show([drawn]);
  assert.equal(listeners.size, 1);
  show([]);
  assert.equal(listeners.size, 0);
});

test("a break of the tunnel keeps the page and the typed text, and only a refusal ends it", { timeout: 30_000 }, async () => {
  let session = () => new Response("{}", { status: 502 });
  const page = openPage("guest", "https://host.invalid/guest?share=s1", () => session());
  // The page waits for some seconds before it connects again. The test does not.
  const real = page.window.setTimeout.bind(page.window);
  page.window.setTimeout = (run: () => void) => real(run, 0);
  const breaks = async () => {
    const source = page.sources.at(-1)!;
    source.readyState = 2;
    source.listeners.get("error")!({});
    await page.settle();
  };
  await breaks();
  assert.equal(page.sources.length, 2, "the first connection is tried again");
  page.emit(view());
  page.emit(snapshot);
  const box = page.document.querySelector("textarea");
  box.value = "half a message";
  for (const answer of [() => new Response("{}", { status: 502 }), (): Response => { throw new TypeError("offline"); }, () => new Response(null, { status: 204 })]) {
    session = answer;
    const before: number = page.sources.length;
    await breaks();
    assert.equal(page.sources.length, before + 1);
    page.emit(view());
    page.emit(snapshot);
    assert.equal(page.document.querySelector("textarea"), box);
    assert.equal(box.value, "half a message");
  }
  session = () => new Response("{}", { status: 403 });
  const before = page.sources.length;
  await breaks();
  assert.match(page.text(), /The shared chat ended/);
  assert.equal(page.sources.length, before);
});

test("earlier messages that arrive after the end do not bring the chat back", { timeout: 30_000 }, async () => {
  let answer!: (response: Response) => void;
  const history = new Promise<Response>((resolve) => { answer = resolve; });
  const page = openPage("guest", "https://host.invalid/guest?share=s1", (url) => (url.includes("/history") ? history : new Response("{}", { status: 403 })));
  page.emit(view());
  page.emit({ ...snapshot, item: { ...snapshot.item, historyCursor: "c1", hasMoreHistory: true } });
  page.document.querySelector("main > button").click();
  const source = page.sources[0]!;
  source.readyState = 2;
  source.listeners.get("error")!({});
  await page.settle();
  assert.match(page.text(), /The shared chat ended/);
  answer(new Response(JSON.stringify({ snapshotSequence: 1, items: [], nextCursor: "c2", hasMoreHistory: true })));
  await page.settle();
  assert.match(page.text(), /The shared chat ended/);
  assert.equal(page.document.querySelector("textarea"), null);
  assert.equal(page.requests.filter(({ url }) => url.includes("/history")).length, 1, "the page asks for no more");
});

test("a break of the tunnel while the link opens does not ask a guest who joined for the name again", { timeout: 30_000 }, async () => {
  let status = 502;
  const page = openPage("guest", "https://host.invalid/guest#s1.signature", () => new Response(null, { status }));
  const real = page.window.setTimeout.bind(page.window);
  page.window.setTimeout = (run: () => void) => real(run, 5);
  await page.settle();
  assert.equal(page.document.querySelector("#name"), null);
  status = 204;
  await page.settle();
  await page.settle();
  assert.equal(page.sources.length, 1);
  assert.equal(page.document.querySelector("#name"), null);
});

test("a refused link, a page without a link and Hebrew", async () => {
  const refused = openPage("guest", "https://host.invalid/guest?share=s1", () => new Response("{}", { status: 403 }), "he-IL");
  assert.equal(refused.document.documentElement.dir, "rtl");
  refused.sources[0]!.readyState = 2;
  refused.sources[0]!.listeners.get("error")!({});
  await refused.settle();
  assert.match(refused.text(), /הקישור הזה לא עובד/);
  const empty = openPage("guest", "https://host.invalid/guest#no-signature");
  assert.match(empty.text(), /This link does not work/);
  assert.equal(empty.requests.length + empty.sources.length, 0);
});

test("a pair link gives its code to the phone app or to the web screens, and the page itself sends it nowhere", async () => {
  const closed = openPage("pair", "https://host.invalid/pair#token=MADEUP12", () => Promise.reject(new TypeError("closed")));
  const open = openPage("pair", "http://192.168.1.5:48100/pair#token=MADEUP12");
  for (const page of [closed, open]) {
    const href = page.document.querySelector('a[href^="t3code://pair"]').getAttribute("href") as string;
    assert.ok(decodeURIComponent(decodeURIComponent(href)).includes("MADEUP12"));
    await page.settle();
    assert.equal(page.requests.length, 1);
    assert.ok(!JSON.stringify(page.requests).includes("MADEUP12"), "the code is in no request");
  }
  const links = (page: typeof open) => [...page.document.querySelectorAll("a.button")].map((link: any) => link.getAttribute("href") as string);
  assert.equal(links(closed).length, 1, "no screens, so only the app");
  assert.match(closed.text(), /port 543/, "the page says what is closed");
  assert.doesNotMatch(open.text(), /port 48200/);
  assert.equal(closed.requests[0]!.url, "https://host.invalid:543/skynet.png");
  assert.equal(links(open)[0], "http://192.168.1.5:48200/pair#token=MADEUP12");
  assert.match(links(open)[1]!, /^t3code:/);
  assert.match(openPage("pair", "https://host.invalid/pair").text(), /no pairing code/);
});

test("the sign-in page of the web screens trades the code, and keeps it out of the history", async () => {
  const page = openPage("browser", "http://192.168.1.5:48200/pair#token=MADEUP12", () => new Response("{}", { status: 401 }));
  assert.equal(page.window.location.href, "http://192.168.1.5:48200/pair");
  assert.deepEqual(page.requests.map(({ url, init }) => [url, init?.method, init?.body]), [["/pair", "POST", '{"credential":"MADEUP12"}']]);
  await page.settle();
  assert.match(page.text(), /pairing/i);
  const signedOut = openPage("browser", "http://192.168.1.5:48200/chat#token=MADEUP12");
  assert.equal(signedOut.requests.length, 0, "only the pairing address takes a code");
});

test("the state: an older page of an old chat is dropped, and another link ends this one", () => {
  let state = applyEvent(initialGuestState, view([proposed("pending")]) as never);
  assert.equal(messagesOutsideChat(state).length, 1);
  state = applyEvent(state, snapshot as never);
  assert.equal(applyHistory(state, "old-cursor", { items: [], nextCursor: null, hasMoreHistory: false } as never), state);
  assert.equal(applyEvent(state, view([], "s2") as never).ended, true);
  assert.deepEqual(readEntry(new URL("https://h.invalid/guest#%E0%A4%A")), { credential: null, shareId: null });
  assert.equal(filesProblem([{ type: "text/plain", size: 0 }]), "unsupported_file");
  assert.equal(filesProblem([{ type: "text/plain", size: 11 * 1024 * 1024 }]), "too_large");
  assert.equal(filesProblem([{ type: "image/png", size: 5 }]), null);
});
