import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import type { ILink, ILinkProvider, Terminal } from "@xterm/xterm";
import { linkTerminal, terminalLinks, webLinkHandler } from "./xterm-links.ts";

const targets = (line: string) => terminalLinks(line).map((link) => link.target);

void test("web addresses end where the sentence around them starts", () => {
  for (const [line, url] of [
    ["see https://example.com/foo(bar).", "https://example.com/foo(bar)"],
    ["(https://example.com)", "https://example.com"],
    ["**https://example.com**", "https://example.com"],
    ["[docs](https://example.com/a?b=1#c) more", "https://example.com/a?b=1#c"],
    ["on http://[::1]:3000/", "http://[::1]:3000/"],
    ["https://example.com/a。次", "https://example.com/a"],
  ] as const) {
    assert.deepEqual(targets(line), [url]);
    assert.equal(terminalLinks(line)[0]?.kind, "url");
  }
});

void test("file paths lose their line number", () => {
  for (const [line, ...paths] of [
    ["modified:   src/config/url.zig", "src/config/url.zig"],
    ["Edit src/main.ts.", "src/main.ts"],
    ["(@scope/pkg/src/a.ts, docs/b.md)", "@scope/pkg/src/a.ts", "docs/b.md"],
    ["src/app/(home)/[[...slug]]/page.tsx", "src/app/(home)/[[...slug]]/page.tsx"],
    ["src/a.ts:3:7 - error", "src/a.ts"],
    ["src/a.ts(3,7): error", "src/a.ts"],
    ["a.ts:3:7: error", "a.ts"],
    ["    at main (/repo/a.js:2:9)", "/repo/a.js"],
    ["    at file:///repo/a%20b.mjs:2:9", "/repo/a b.mjs"],
    ['  File "main.py", line 12, in f', "main.py"],
    ["open 'my dir/a.txt'", "my dir/a.txt"],
    ["cp /bin/foo.sh src/b.ts", "/bin/foo.sh", "src/b.ts"],
    ["קבצים/מסמך.md", "קבצים/מסמך.md"],
    [String.raw`C:\repo\a.ts:3`, String.raw`C:\repo\a.ts`],
  ] as const)
    assert.deepEqual(targets(line), paths, line);
});

void test("text, folders and other addresses are not links", () => {
  for (const line of [
    "// a comment",
    "Node.js is fast",
    "at 12:30:45",
    "README",
    "cd ../..",
    "ls /usr/share/foo",
    "s3://bucket/key.txt",
    "javascript:alert(1)",
  ])
    assert.deepEqual(targets(line), [], line);
});

const opened: string[] = [];
const files: string[] = [];
const realWindow = globalThis.window;
const realNavigator = Object.getOwnPropertyDescriptor(globalThis, "navigator");
Object.assign(globalThis, { window: { open: (url: string) => void opened.push(url) } });
Object.defineProperty(globalThis, "navigator", {
  configurable: true,
  value: { platform: "MacIntel", userAgent: "Macintosh" },
});
afterEach(() => {
  opened.length = 0;
  files.length = 0;
});
process.on("exit", () => {
  Object.assign(globalThis, { window: realWindow });
  if (realNavigator) Object.defineProperty(globalThis, "navigator", realNavigator);
});

const click = (keys: Partial<MouseEvent> = {}) =>
  ({ metaKey: false, ctrlKey: false, ...keys }) as MouseEvent;

/** The links that a row offers. A row that starts with "+" continues the row before; 界 is wide. */
function linksOn(rows: string[], row: number, canOpen = true): ILink[] {
  const lines = rows.map((text) => {
    const chars = [...text.replace(/^\+/, "")].flatMap((c) => (c === "界" ? [c, ""] : [c]));
    return {
      isWrapped: text.startsWith("+"),
      length: chars.length,
      getCell: (x: number) => ({
        getChars: () => chars[x],
        getWidth: () => (chars[x] === "界" ? 2 : chars[x] === "" ? 0 : 1),
      }),
    };
  });
  let provider: ILinkProvider | undefined;
  const term = {
    buffer: { active: { getLine: (y: number) => lines[y] } },
    registerLinkProvider: (next: ILinkProvider) => {
      provider = next;
      return { dispose() {} };
    },
  };
  linkTerminal(term as unknown as Terminal, () => (canOpen ? (path) => void files.push(path) : null));
  let found: ILink[] = [];
  provider?.provideLinks(row, (links) => (found = links ?? []));
  return found;
}

void test("a link over wrapped rows is one link, from each row", () => {
  const rows = ["$", "see https://example.com/a", "+/bc?x=1", "done"];
  for (const row of [2, 3]) {
    const [link] = linksOn(rows, row);
    assert.equal(link?.text, "https://example.com/a/bc?x=1");
    assert.deepEqual(link?.range, { start: { x: 5, y: 2 }, end: { x: 7, y: 3 } });
  }
});

void test("a wide character moves the link by two cells", () => {
  const [link] = linksOn(["界 src/界.md"], 1);
  assert.deepEqual(link?.range, { start: { x: 4, y: 1 }, end: { x: 12, y: 1 } });
});

void test("only Cmd+click opens a link", () => {
  const [web, file] = linksOn(["https://example.com src/a.ts:3"], 1);
  for (const event of [click(), click({ ctrlKey: true }), click({ metaKey: true, ctrlKey: true })]) {
    web?.activate(event, web.text);
    file?.activate(event, file.text);
    webLinkHandler.activate(event, "https://example.com", web!.range);
  }
  assert.deepEqual([opened, files], [[], []]);
  web?.activate(click({ metaKey: true }), web.text);
  file?.activate(click({ metaKey: true }), file.text);
  assert.deepEqual([opened, files], [["https://example.com"], ["src/a.ts"]]);
});

void test("an address that a program marks opens only for http and https", () => {
  const range = { start: { x: 1, y: 1 }, end: { x: 2, y: 1 } };
  for (const url of ["file:///etc/passwd", "javascript:alert(1)", "vscode://x", "https://ok.test/"])
    webLinkHandler.activate(click({ metaKey: true }), url, range);
  assert.deepEqual(opened, ["https://ok.test/"]);
});

void test("a terminal without a project folder offers no file links", () => {
  assert.deepEqual(
    linksOn(["https://example.com src/a.ts"], 1, false).map((link) => link.text),
    ["https://example.com"],
  );
});
