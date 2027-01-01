import assert from "node:assert/strict";
import path from "node:path";
import { test } from "node:test";
import { createJiti } from "jiti";

// The module imports the engine client by its alias, which plain Node does not know.
const jiti = createJiti(import.meta.url, { jsx: true, alias: { "@/": `${path.resolve("src")}/` } });
const { canOpenInEditor, chosenFirst, openWithEditor } = await jiti.import<typeof import("./desktop-editors")>("./desktop-editors.ts");
const { PAIRED_ENV, READ_ONLY_ENV, pairedFetch } = await jiti.import<typeof import("./__fixtures__/paired-fetch")>(
  "./__fixtures__/paired-fetch.ts",
);

const editors = ["vscode", "zed", "pycharm"].map((id) => ({ id, label: id }));
const order = (chosen: string | null) => chosenFirst({ editors, chosen }).map(({ id }) => id);

test("the last choice comes first and the others keep their order", () => {
  assert.deepEqual(order("pycharm"), ["pycharm", "vscode", "zed"]);
});

test("no choice, or an editor that is gone, keeps the list", () => {
  assert.deepEqual(order(null), ["vscode", "zed", "pycharm"]);
  assert.deepEqual(order("gone"), ["vscode", "zed", "pycharm"]);
});

const MAC = { userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", maxTouchPoints: 0 };
const IPHONE = { userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)", maxTouchPoints: 5 };

/** A browser that used a pairing link, and what it opens and sends. */
function browser(hostname: string, env: object = PAIRED_ENV, device = MAC, url: string | null = "vscode://a/b") {
  const went: string[] = [];
  const bodies: unknown[] = [];
  const saved = new Map<string, string>();
  const localStorage = {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => void saved.set(key, value),
  };
  const location = { hostname, origin: `http://${hostname}`, href: `http://${hostname}/`, assign: (to: string) => void went.push(to) };
  const backend = pairedFetch((call, body) => {
    if (call.endsWith("/editors/list")) return { result: [{ id: "zed", name: "Zed" }, { id: "file-manager", name: "Finder" }] };
    bodies.push(body);
    return { result: call.endsWith("/editors/link") ? url : null };
  });
  const fetch = ((input: string, init?: RequestInit) => backend.fetch(new URL(input, location.origin), init)) as typeof globalThis.fetch;
  for (const [name, value] of Object.entries({
    window: { __APP_ENV__: env, location, localStorage, addEventListener() {}, removeEventListener() {} },
    localStorage,
    navigator: device,
    fetch,
  }))
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  return { went, bodies, ...backend };
}

test("a paired browser on another computer opens VS Code there, and gets the SSH hint once", async () => {
  const page = browser("mac.local", READ_ONLY_ENV);
  assert.equal(canOpenInEditor(), true);
  assert.equal(await openWithEditor("/code/app", "a.ts", 3, null), "over_ssh");
  assert.equal(await openWithEditor("/code/app", null, null, "vscode"), true);
  assert.deepEqual(page.went, ["vscode://a/b", "vscode://a/b"]);
  assert.deepEqual(page.bodies, [{ args: [{ folder: "/code/app", file: "a.ts" }] }, { args: [{ folder: "/code/app" }] }]);
  assert.deepEqual(page.refused, []);
});

test("without an SSH address the page stays and says it", async () => {
  const page = browser("mac.local", PAIRED_ENV, MAC, null);
  assert.equal(await openWithEditor("/code/app", null, null, null), "no_ssh");
  assert.deepEqual(page.went, []);
});

test("a paired browser on the same computer opens the editor through the engine, with T3's scope", async () => {
  for (const host of ["localhost", "127.0.0.1", "[::1]"]) {
    const page = browser(host);
    assert.equal(canOpenInEditor(), true);
    assert.equal(await openWithEditor("/code/app", "a.ts", 3, "zed"), true);
    assert.deepEqual(page.bodies, [{ args: [{ folder: "/code/app", editor: "zed", file: "a.ts", line: 3 }] }]);
    assert.deepEqual([page.went, page.refused], [[], []]);
    browser(host, READ_ONLY_ENV);
    assert.equal(canOpenInEditor(), false);
  }
});

test("a phone, an iPad and a browser without a pairing link offer no editor", () => {
  browser("mac.local", PAIRED_ENV, IPHONE);
  assert.equal(canOpenInEditor(), false);
  browser("mac.local", PAIRED_ENV, { ...MAC, maxTouchPoints: 5 });
  assert.equal(canOpenInEditor(), false);
  browser("mac.local", { localMode: true });
  assert.equal(canOpenInEditor(), false);
});
