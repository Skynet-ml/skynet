/*
 * Copies a project to a linked computer, and opens a folder in WSL, from the composer's workspace menu in jsdom, with
 * a fake engine.
 * copy-project.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The repository picker's skeleton imports a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The chip's tooltip measures its trigger when focus returns to it; jsdom has no ResizeObserver.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The provider icons read a media query on import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
// The menus scroll their items and capture the pointer; jsdom can do neither.
Object.assign(dom.window.Element.prototype, {
  scrollIntoView() {},
  hasPointerCapture: () => false,
  releasePointerCapture() {},
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { localMode: true };

const { createRoot } = await import("react-dom/client");

after(() => dom.window.close());

/** Each call to the engine, as "group/method" and its arguments. */
let calls: Array<[string, ...unknown[]]> = [];
/** The answers of the fake engine. A missing one is an engine error. */
let engine: Record<string, (...args: never[]) => unknown> = {};
const streams = new Map<string, (value: unknown) => void>();
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input instanceof Request ? input.url : input), "http://localhost");
  if (pathname.endsWith("/local/engine/status")) return Response.json({ state: "ready" });
  const [, group, method] = /\/v1\/([^/]+)\/([^/]+)$/.exec(pathname) ?? [];
  if (!group) return Response.json({}, { status: 404 });
  const { args } = JSON.parse(String(init?.body)) as { args: never[] };
  const name = `${group}/${method}`;
  if (method!.startsWith("watch")) {
    return new Response(
      new ReadableStream<Uint8Array>({
        start(stream) {
          const encoder = new TextEncoder();
          streams.set(name, (value) =>
            stream.enqueue(encoder.encode(`${JSON.stringify({ type: "value", value })}\n`)),
          );
          init?.signal?.addEventListener("abort", () => {
            streams.delete(name);
            stream.error(new DOMException("Aborted", "AbortError"));
          });
        },
      }),
    );
  }
  calls.push([name, ...args]);
  try {
    if (!engine[name]) throw new Error("no answer");
    return Response.json({ result: (await engine[name](...args)) ?? null });
  } catch (error) {
    const { reason } = error as { reason?: string };
    return Response.json({ code: "failed", message: "raw engine text", reason }, { status: 502 });
  }
}) as typeof fetch;

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 20)));
const button = (text: string) =>
  [...document.body.querySelectorAll<HTMLButtonElement>("button")].find(
    (one) => (one.getAttribute("aria-label") ?? one.textContent) === text,
  );
const press = async (text: string) => {
  const found = button(text);
  assert.ok(found, `no button "${text}" in: ${document.body.textContent}`);
  await React.act(async () => found.click());
  await settle();
};
const field = (label: string) => {
  const name = [...document.body.querySelectorAll("label")].find((one) => one.textContent === label);
  assert.ok(name, `no field "${label}"`);
  return document.getElementById(name.htmlFor) as HTMLInputElement;
};
const type = async (input: HTMLInputElement, text: string) => {
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, text);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await settle();
};
const emit = async (name: string, value: unknown) => {
  await React.act(async () => streams.get(name)!(value));
  await settle();
};
const shown = () => document.body.textContent ?? "";

async function render(node: React.ReactNode) {
  calls = [];
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  await settle();
  return async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
}

const { WorkspaceChip } = await import("./WorkspaceChip");
const { LINKS_EVENT } = await import("@/features/computer-links/linked-chats");
type WorkspaceValue = NonNullable<React.ComponentProps<typeof WorkspaceChip>["value"]>;

const FOLDER = "/code/app";
const SSH = { protocol: "ssh", url: "ssh://git@example.com/me/app.git" };
const HTTPS = { protocol: "https", url: "https://example.com/me/app.git" };
const LAPTOP = { environmentId: "e1", name: "Laptop", destination: "~/app" };
const DESK = { environmentId: "e2", name: "Desk", destination: "~/work/app" };
const ENV_FILE = { path: ".env", bytes: 1536, tooLarge: false, usual: true };
const LOG = { path: "debug.log", bytes: 10, tooLarge: false, usual: false };
const BIG = { path: "data.bin", bytes: 9_000_000, tooLarge: true, usual: false };
const COPY = {
  environmentId: "e1",
  computer: "Laptop",
  clone: {
    id: "c1",
    folder: "/home/me/app",
    name: "me/app",
    phase: "running",
    stage: "receiving",
    percent: 41.6,
    stalled: false,
    error: null,
  },
  files: "waiting",
  failures: [],
  linked: true,
};
const answers = (): typeof engine => ({
  "projectCopies/prepare": () => ({ addresses: [SSH, HTTPS], targets: [LAPTOP, DESK] }),
  "projectCopies/files": () => ({ files: [ENV_FILE, LOG, BIG], truncated: false }),
  "projectCopies/start": () => ({ environmentId: "e1", id: "c1" }),
  "projectCopies/cancel": () => true,
  "projectCopies/retry": () => true,
  "projectCopies/dismiss": () => null,
});
const last = (name: string) => calls.filter(([one]) => one === name).at(-1)?.slice(1);

async function open(value: WorkspaceValue | null = { provider: "local", repository: null, path: FOLDER }) {
  (dom.window as unknown as { skynetDesktop: unknown }).skynetDesktop = { pickFolder: async () => null };
  const close = await render(<WorkspaceChip value={value} onChange={() => {}} allowFolder chats={[]} />);
  await openMenu();
  return close;
}
const openMenu = () =>
  press(
    document.body.querySelector('button[aria-label^="Project for this chat"]')!.getAttribute("aria-label")!,
  );
const openDialog = () => press("Copy to another computer…");
const box = (path: string) =>
  [...document.body.querySelectorAll("label")]
    .find((one) => one.textContent?.startsWith(path))!
    .querySelector("input")!;
const toggle = async (path: string) => {
  await React.act(async () => box(path).click());
  await settle();
};
const pick = async (label: string, option: string) => {
  const trigger = field(label) as unknown as HTMLElement;
  await React.act(async () => {
    trigger.focus();
    trigger.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
  });
  await settle();
  const found = [...document.body.querySelectorAll<HTMLElement>('[role="option"]')].find(
    (one) => one.textContent === option,
  );
  assert.ok(found, `no option "${option}"`);
  await React.act(async () => {
    found.focus();
    found.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  await settle();
};

void test("the menu has no copy without a folder of this computer", async () => {
  engine = answers();
  const close = await open(null);
  try {
    assert.equal(button("Copy to another computer…"), undefined);
  } finally {
    await close();
  }
});

void test("the project and only the checked files go to the chosen computer", async () => {
  engine = answers();
  let reloads = 0;
  const count = () => (reloads += 1);
  window.addEventListener(LINKS_EVENT, count);
  const close = await open();
  try {
    await openDialog();
    assert.equal(field("Folder on that computer").value, "~/app");
    assert.equal(box(".env").checked, true);
    assert.equal(box("debug.log").checked, false);
    assert.equal(box("data.bin").disabled, true);
    assert.equal(last("projectCopies/start"), undefined, "nothing goes before the user starts it");
    // The path was for the first computer, so it does not go to the second one.
    await type(field("Folder on that computer"), "~/mine");
    await pick("Computer", "Desk");
    assert.equal(field("Folder on that computer").value, "~/work/app");
    await pick("Clone from", HTTPS.url);
    await toggle(".env");
    await toggle("debug.log");
    await press("Copy");
    assert.deepEqual(last("projectCopies/start"), [
      { folder: FOLDER, environmentId: "e2", protocol: "https", destination: "~/work/app", files: ["debug.log"] },
    ]);

    await emit("projectCopies/watch", [COPY]);
    assert.match(shown(), /me\/app · LaptopDownloading… 42%/);
    await press("Cancel");
    assert.deepEqual(last("projectCopies/cancel"), ["e1", "c1"]);
    // The copy goes on after the dialog closes, and the chip shows it.
    await press("Close");
    assert.ok(button("Downloading… 42%"));
    assert.equal(reloads, 0);
    await emit("projectCopies/watch", [{ ...COPY, clone: { ...COPY.clone, phase: "done" }, files: "done" }]);
    assert.ok(reloads > 0, "a new chat can start there now");
    await press("The project is there");
    await press("Close");
    assert.equal(button("The project is there"), undefined);
    assert.equal(streams.size, 0, "the list is still open");
  } finally {
    await close();
    window.removeEventListener(LINKS_EVENT, count);
  }
});

void test("a failed start keeps the form and shows no engine text", async () => {
  engine = { ...answers(), "projectCopies/start": undefined as never };
  const close = await open();
  try {
    await openDialog();
    await press("Copy");
    assert.match(shown(), /The copy did not start/);
    assert.doesNotMatch(shown(), /raw engine text/);
    assert.ok(button("Copy"));
  } finally {
    await close();
  }
});

void test("a copy that ended says which files did not go, and can be tried again or removed", async () => {
  engine = answers();
  const close = await open();
  try {
    await openDialog();
    await emit("projectCopies/watch", [
      {
        ...COPY,
        clone: { ...COPY.clone, phase: "done" },
        files: "failed",
        failures: [{ path: ".env", reason: "not_written" }],
      },
    ]);
    assert.match(shown(), /some files did not go/);
    assert.match(shown(), /\.env · Could not be written there/);
    assert.equal(button("Cancel"), undefined);
    await emit("projectCopies/watch", [{ ...COPY, clone: { ...COPY.clone, phase: "cancelled" } }]);
    await press("Try again");
    assert.deepEqual(last("projectCopies/retry"), ["e1", "c1"]);
    await emit("projectCopies/watch", [{ ...COPY, linked: false }]);
    assert.match(shown(), /The link ended/);
    assert.equal(button("Try again"), undefined);
    await press("Remove");
    assert.deepEqual(last("projectCopies/dismiss"), ["e1", "c1"]);
  } finally {
    await close();
  }
});

void test("a computer that leaves the list does not become another one", async () => {
  engine = answers();
  const close = await open();
  try {
    await openDialog();
    await type(field("Folder on that computer"), "~/mine");
    engine["projectCopies/prepare"] = () => ({ addresses: [SSH, HTTPS], targets: [DESK] });
    await emit("projectCopies/watch", [{ ...COPY, clone: { ...COPY.clone, phase: "done" }, files: "done" }]);
    assert.match(field("Computer").textContent!, /Choose a computer/);
    assert.equal(field("Folder on that computer").value, "");
    assert.equal(button("Copy")!.disabled, true);
    await pick("Computer", "Desk");
    assert.equal(field("Folder on that computer").value, "~/work/app");
    assert.equal(button("Copy")!.disabled, false);
  } finally {
    await close();
  }
});

void test("each file that goes shows by name, also outside the search and when the list fails", async () => {
  engine = {
    ...answers(),
    "projectCopies/files": ({ query }: { query?: string }) => {
      if (query === "broken") throw new Error("no list");
      return { files: query ? [LOG] : [ENV_FILE, LOG], truncated: false };
    },
  };
  const close = await open();
  try {
    await openDialog();
    assert.doesNotMatch(shown(), /Also chosen/);
    for (const text of ["debug", "broken"]) {
      await type(document.body.querySelector('input[aria-label="Search the ignored files"]')!, text);
      await React.act(async () => new Promise((done) => setTimeout(done, 250)));
      assert.match(shown(), /Also chosen/);
      assert.equal(box(".env").checked, true, text);
    }
    await toggle(".env");
    assert.doesNotMatch(shown(), /\.env/);
    await press("Copy");
    assert.deepEqual((last("projectCopies/start")![0] as { files: string[] }).files, []);
  } finally {
    await close();
  }
});

void test("each state of a copy has its way out", async () => {
  engine = answers();
  const close = await open();
  try {
    await openDialog();
    const actions = () => ["Cancel", "Remove", "Try again"].filter((text) => button(text));
    const done = { ...COPY, clone: { ...COPY.clone, phase: "done" } };
    const failures = [{ path: ".env", reason: "not_sent" }];
    await emit("projectCopies/watch", [COPY]);
    assert.deepEqual(actions(), ["Cancel"]);
    assert.match(shown(), /Keep Skynet open/);
    await emit("projectCopies/watch", [{ ...done, files: "copying" }]);
    assert.deepEqual(actions(), ["Cancel"]);
    await emit("projectCopies/watch", [{ ...COPY, stopping: true }]);
    assert.deepEqual(actions(), ["Remove"]);
    assert.match(shown(), /No more files go/);
    await emit("projectCopies/watch", [{ ...done, files: "failed", failures }]);
    assert.deepEqual(actions(), ["Remove", "Try again"]);
    assert.match(shown(), /\.env · Not sent/);
    await emit("projectCopies/watch", [{ ...COPY, clone: { ...COPY.clone, phase: "failed" }, files: "failed", failures, gone: true }]);
    assert.deepEqual(actions(), ["Remove"]);
    assert.match(shown(), /not on that computer\. Start a new copy/);
  } finally {
    await close();
  }
});

void test("an old search answer does not replace the newer list", async () => {
  const waiting = new Map<string, (value: unknown) => void>();
  engine = {
    ...answers(),
    "projectCopies/files": ({ query }: { query?: string }) =>
      query ? new Promise((done) => waiting.set(query, done)) : { files: [ENV_FILE], truncated: true },
  };
  const close = await open();
  try {
    await openDialog();
    assert.match(shown(), /Not all files show/);
    const input = document.body.querySelector<HTMLInputElement>('input[aria-label="Search the ignored files"]')!;
    const search = async (text: string) => {
      await type(input, text);
      await React.act(async () => new Promise((done) => setTimeout(done, 250)));
    };
    await search("a");
    await search("ab");
    await React.act(async () => waiting.get("ab")!({ files: [{ ...LOG, path: "new.log" }], truncated: false }));
    await settle();
    await React.act(async () => waiting.get("a")!({ files: [{ ...LOG, path: "old.log" }], truncated: false }));
    await settle();
    assert.match(shown(), /new\.log/);
    assert.doesNotMatch(shown(), /old\.log/);
    // A search changes what shows and not what goes.
    await press("Copy");
    assert.deepEqual((last("projectCopies/start")![0] as { files: string[] }).files, [".env"]);
  } finally {
    await close();
  }
});

void test("the dialog says why there is nothing to copy, and can load again", async () => {
  engine = { ...answers(), "projectCopies/prepare": undefined as never };
  const close = await open();
  try {
    await openDialog();
    assert.match(shown(), /The linked computers did not load/);
    engine = { ...answers(), "projectCopies/prepare": () => ({ addresses: [], targets: [] }) };
    await press("Retry");
    assert.match(shown(), /This project has no remote repository/);
    assert.equal(button("Copy"), undefined);
    await press("Close");
    engine = { ...answers(), "projectCopies/prepare": () => ({ addresses: [SSH], targets: [] }) };
    await openMenu();
    await openDialog();
    assert.match(shown(), /No computer can take this project now/);
  } finally {
    await close();
  }
});

const LINUX = { environmentId: "w1", name: "Ubuntu", wsl: true, host: "Ubuntu", username: null, port: null, status: "connected", problem: null };
const HOME = "\\\\wsl.localhost\\Ubuntu\\home\\me";

/** The chip with the folder that the window of Windows gives, and the folders that the chat got. */
async function linuxMenu(picked: string | null, computers: unknown[] = [LINUX]) {
  const sent: unknown[] = [];
  const starts: unknown[][] = [];
  (dom.window as unknown as { skynetDesktop: unknown }).skynetDesktop = {
    pickFolder: async (...start: unknown[]) => (starts.push(start), picked),
  };
  const Chip = () => {
    const [value, setValue] = React.useState<WorkspaceValue | null>(null);
    return (
      <WorkspaceChip value={value} onChange={(next) => (sent.push(next?.path ?? null), setValue(next))} allowFolder chats={[]} />
    );
  };
  const close = await render(<Chip />);
  await openMenu();
  await emit("sshComputers/watch", { computers, adding: null, prompt: null });
  return { sent, starts, close };
}

void test("the menu opens a folder in each connected Linux system, and a folder of Windows goes there too", async () => {
  engine = {
    "sshComputers/wslHome": () => HOME,
    "sshComputers/openWslFolder": () => ({ environmentId: "w1", name: "Ubuntu", project: "p", folder: "\\\\wsl.localhost\\Ubuntu\\mnt\\c\\code" }),
  };
  const off = { ...LINUX, environmentId: "w2", name: "Debian", status: "offline" };
  const ssh = { ...LINUX, environmentId: "s1", name: "Studio", wsl: false };
  const { sent, starts, close } = await linuxMenu("C:\\code", [LINUX, off, ssh]);
  assert.equal(button("Open folder in Debian…"), undefined);
  assert.equal(button("Open folder in Studio…"), undefined);
  await press("Open folder in Ubuntu…");
  assert.deepEqual(starts, [[HOME]], "the window starts in the Linux home folder");
  assert.deepEqual(last("sshComputers/openWslFolder"), [{ folder: "C:\\code", environmentId: "w1" }]);
  assert.deepEqual(sent, ["\\\\wsl.localhost\\Ubuntu\\mnt\\c\\code"]);
  await close();
});

void test("a WSL folder from the usual window is checked first; a folder of Windows is not", async () => {
  engine = { "sshComputers/openWslFolder": () => ({ environmentId: "w1", name: "Ubuntu", project: "p", folder: `${HOME}\\app` }) };
  const linux = await linuxMenu("\\\\wsl$\\Ubuntu\\home\\me\\app");
  await press("Open folder…");
  assert.deepEqual(last("sshComputers/openWslFolder"), [{ folder: "\\\\wsl$\\Ubuntu\\home\\me\\app" }]);
  assert.deepEqual(linux.sent, [`${HOME}\\app`]);
  await linux.close();
  const windows = await linuxMenu("C:\\code");
  await press("Open folder…");
  assert.equal(last("sshComputers/openWslFolder"), undefined);
  assert.deepEqual(windows.sent, ["C:\\code"]);
  await windows.close();
});

void test("a WSL folder that no engine can use says why, and the chat keeps its project", async () => {
  const { toast } = await import("react-toastify");
  const said: unknown[] = [];
  const real = toast.error;
  toast.error = ((text: unknown) => said.push(text)) as never;
  try {
    for (const reason of ["no_wsl", "not_added", "wsl_offline", "no_folder"]) {
      engine = { "sshComputers/openWslFolder": () => Promise.reject(Object.assign(new Error(), { reason })) };
      const { sent, close } = await linuxMenu(`${HOME}\\app`);
      await press("Open folder…");
      assert.deepEqual(sent, [], reason);
      await close();
    }
  } finally {
    toast.error = real;
  }
  assert.match(said[0] as string, /has no WSL/);
  assert.match(said[1] as string, /Add it in Settings/);
  assert.match(said[2] as string, /does not answer/);
  assert.match(said[3] as string, /does not have this folder/);
});

void test("a slow Linux system does not replace a newer choice", async () => {
  let answer = (_: unknown) => {};
  engine = { "sshComputers/openWslFolder": () => new Promise((done) => (answer = done)) };
  const { sent, close } = await linuxMenu(`${HOME}\\app`);
  await press("Open folder…");
  (dom.window as unknown as { skynetDesktop: unknown }).skynetDesktop = { pickFolder: async () => "C:\\newer" };
  await openMenu();
  await press("Open folder…");
  await React.act(async () => answer({ environmentId: "w1", name: "Ubuntu", project: "p", folder: `${HOME}\\app` }));
  await settle();
  assert.deepEqual(sent, ["C:\\newer"]);
  await close();
});

void test("the folders of the other computer show, and the chosen one takes the project", async () => {
  const HOME = {
    path: "/home/me/",
    parent: "/home",
    folders: [{ name: "work", path: "/home/me/work" }, { name: "slow", path: "/home/me/slow" }],
  };
  const waiting: Array<(value: unknown) => void> = [];
  const folders: Record<string, unknown> = {
    "": HOME,
    "/home": { path: "/home/", parent: "/", folders: [{ name: "me", path: "/home/me" }] },
    "/home/me": HOME,
    "/home/me/work": { path: "/home/me/work/", parent: "/home/me", folders: [] },
  };
  engine = {
    ...answers(),
    "projectCopies/browse": ({ path }: { path: string }) => {
      if (path === "/home/me/slow") return new Promise((done) => waiting.push(done));
      if (!folders[path]) throw new Error("no folder");
      return folders[path];
    },
  };
  const close = await open();
  try {
    await openDialog();
    assert.equal(last("projectCopies/browse"), undefined, "nothing is read before the user asks");
    await press("Browse the folders on that computer");
    assert.deepEqual(last("projectCopies/browse"), [{ environmentId: "e1", path: "" }]);
    await press("Folder above");
    await press("me");
    await press("work");
    assert.match(shown(), /No folders here/);
    await press("Put it here");
    assert.equal(field("Folder on that computer").value, "/home/me/work/app");
    assert.equal(button("Put it here"), undefined, "the list closes");

    // A folder that does not open has a way out.
    folders["/home/me/work"] = undefined;
    await press("Browse the folders on that computer");
    assert.match(shown(), /The folder did not open/);
    assert.doesNotMatch(shown(), /raw engine text/);
    await press("Home folder");

    // The answer of a computer that the user left does not show for the next one.
    await press("slow");
    await pick("Computer", "Desk");
    await React.act(async () => waiting[0]!({ path: "/late/", parent: "/", folders: [] }));
    await settle();
    assert.doesNotMatch(shown(), /late/);
    folders[""] = { path: "C:\\", parent: null, folders: [] };
    await press("Browse the folders on that computer");
    assert.deepEqual(last("projectCopies/browse"), [{ environmentId: "e2", path: "" }]);
    assert.equal(button("Folder above"), undefined);
    await press("Put it here");
    assert.equal(field("Folder on that computer").value, "C:\\app");
  } finally {
    await close();
  }
});
