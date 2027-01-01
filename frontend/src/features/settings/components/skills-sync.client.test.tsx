import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { FULL_TRANSLATION_LOCALES } from "@/shared/lib/locale";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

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
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

/** One row of the preview. */
function skill(name: string, secret = false) {
  return { name, digest: `digest-${name}`, secret };
}

/** A preview of the user's own skills, with no plugin. */
const previewed = (send: unknown[], skipped: unknown[] = []) => ({
  send,
  skipped,
  plugins: [],
});

/** The state of a sync that is on. */
function running(more: Record<string, unknown> = {}) {
  return {
    on: true,
    syncing: false,
    synced_at: null,
    error: null,
    waiting: [],
    skipped: [],
    copies: [],
    choice: { all: true, skills: {}, all_plugins: true, plugins: {} },
    plugins: {},
    ...more,
  };
}

/** A version from the account that needs an approval. */
function version(id: string, name: string, more: Record<string, unknown> = {}) {
  return { id, name, digest: `d-${id}`, source: "mac", replaces: "", ...more };
}

/** A name as the sentences show it, apart from their direction. */
const iso = (name: string) => `\u2068${name}\u2069`;

// eslint-disable-next-line no-restricted-syntax -- a skill name is user content, not interface text
const HEBREW = "פריסה";
/** The state of a sync that is off. */
const OFF = { on: false, copies: [], copies_hidden: false };
let state: Record<string, unknown> = OFF;
let preview: { status: number; body: unknown } = {
  status: 200,
  body: previewed([skill("deploy"), skill(HEBREW, true)]),
};
let stateStatus = 200;
/** The files of each version, by its id. */
let files: Record<string, unknown> = {};
/** Holds the answer of the next request that is not a read, until the test releases it. */
let gate: Promise<void> | null = null;
/** The answer of a change that the server refuses. */
let refusal: { status: number; body: unknown } | null = null;
const requests: Array<{ call: string; body: unknown }> = [];
/** The changes, without the reads. */
const changes = () => requests.filter(({ call }) => !call.startsWith("GET"));
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname, search } = new URL(String(input));
  const method = init?.method ?? "GET";
  const answer = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  requests.push({
    call: `${method} ${pathname}${search}`,
    body: init?.body ? JSON.parse(String(init.body)) : null,
  });
  if (!pathname.startsWith("/local/skills-sync")) throw new Error(`unexpected ${pathname}`);
  if (gate && (method !== "GET" || pathname.endsWith("/preview"))) await gate;
  if (pathname.endsWith("/preview")) return answer(preview.body, preview.status);
  if (pathname.includes("/files/")) {
    const found = files[pathname.split("/").at(-1)!];
    return found ? answer(found) : answer({ detail: "gone" }, 409);
  }
  if (method !== "GET" && refusal) return answer(refusal.body, refusal.status);
  if (method === "PUT")
    state = (JSON.parse(String(init!.body)) as { on: boolean }).on ? running() : OFF;
  return answer(state, method === "GET" ? stateStatus : 200);
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { ToastContainer } = await import("react-toastify");
const { LocaleProvider } = await import("@/shared/providers");
const { msg } = await import("@/shared/lib/messages");
const { SkillsSync, useSkillsSync } = await import("./SkillsSync");
const { forgetResource, useResourceAccount } = await import("@/shared/hooks/use-cached-resource");
after(() => dom.window.close());

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 0)));
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find(
    (node) => (node.getAttribute("aria-label") ?? node.textContent) === label,
  );
const click = async (label: string) => {
  const found = button(label);
  assert.ok(found, `a button "${label}"`);
  await React.act(async () => found.click());
  await settle();
};
const text = () => document.body.textContent!;
const switchLabel = () => msg("settings.skills.sync.label");
const confirmLabel = () => msg("settings.skills.sync.turn_on");
const checked = () => button(switchLabel())!.getAttribute("aria-checked");

let switchAccount: (account: string) => void = () => {};
const Page = () => <SkillsSync control={useSkillsSync()} />;
/** The settings of one account, which start new for the next one. */
function Account() {
  const [account, setAccount] = React.useState("first");
  switchAccount = setAccount;
  return <Page key={useResourceAccount(account)} />;
}

/** Mount the row with a first state, run `body`, and unmount it. */
async function withSync(
  first: Record<string, unknown>,
  body: () => Promise<void>,
  status = 200,
  versions: Record<string, unknown> = {},
) {
  state = first;
  stateStatus = status;
  files = { w1: added(), c2: { ...added(), replaces: "mine" }, ...versions };
  gate = null;
  refusal = null;
  requests.length = 0;
  forgetResource("local:skills-sync");
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <Account />
          <ToastContainer />
        </LocaleProvider>,
      ),
    );
    await settle();
    await body();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}

/** The answer for a version that this Mac does not have. */
const added = (text = "hello") => ({
  replaces: "",
  files: [{ path: "SKILL.md", change: "added", text }],
});
/** Wait longer than one poll. */
const poll = () => React.act(async () => new Promise((done) => setTimeout(done, 3200)));
const reads = () => requests.filter(({ call }) => call === "GET /local/skills-sync").length;

void test("the switch shows the list and sends nothing before the user confirms", () =>
  withSync(OFF, async () => {
    assert.equal(checked(), "false");
    assert.match(text(), /stored on Skynet's servers/);
    await click(switchLabel());
    assert.ok(text().includes("deploy") && text().includes(HEBREW));
    assert.equal(text().split(msg("settings.skills.sync.secret")).length, 2, "one marked skill");
    assert.equal(changes().length, 0);

    await click(msg("settings.security.macs.cancel"));
    assert.equal(changes().length, 0);
    assert.equal(checked(), "false");

    await click(switchLabel());
    await click(confirmLabel());
    // The marked skill is not approved by this answer; it waits for its own.
    assert.deepEqual(changes(), [
      { call: "PUT /local/skills-sync", body: { on: true, approved: [], target: { kind: "all" } } },
    ]);
    assert.equal(checked(), "true");
    assert.ok(!button(confirmLabel()), "the dialog closed");

    await click(switchLabel());
    assert.deepEqual(changes().at(-1)!.body, { on: false, approved: [] });
    assert.equal(checked(), "false");
  }));

void test("the sync waits while the chats run in Linux", async () => {
  const own = window as unknown as { skynetDesktop?: unknown };
  own.skynetDesktop = { wslEngine: { state: async () => ({ running: "Ubuntu" }) } };
  try {
    await withSync(running({ error: "failed" }), async () => {
      assert.equal(text(), msg("settings.skills.sync.paused_in_linux"));
      assert.ok(!button(switchLabel()));
      const before = reads();
      await poll();
      assert.equal(reads(), before, "no poll");
      assert.equal(changes().length, 0);
    });
  } finally {
    delete own.skynetDesktop;
  }
});

void test("a preview that fails turns nothing on", () =>
  withSync(OFF, async () => {
    const good = preview;
    preview = { status: 503, body: { detail: "down" } };
    await click(switchLabel());
    preview = good;
    assert.ok(!button(confirmLabel()));
    assert.equal(changes().length, 0);
    assert.equal(checked(), "false");
    assert.ok(document.querySelector('[role="alert"]'));
  }));

void test("each waiting version is approved alone, with its exact digest", () =>
  withSync(
    running({
      waiting: [
        { name: "deploy", digest: "d1", side: "mac" },
        { ...version("w1", HEBREW, { digest: "d2" }), side: "web" },
      ],
    }),
    async () => {
      assert.ok(text().includes(`${iso("deploy")} was not sent`));
      const waiting = state;
      await click("Send deploy anyway");
      assert.deepEqual(changes().at(-1)!.body, {
        on: true,
        approved: [{ name: "deploy", digest: "d1", side: "mac" }],
      });
      state = waiting;
      await React.act(async () => new Promise((done) => setTimeout(done, 3200)));
      await settle();
      await click(`Add ${HEBREW} to this computer`);
      assert.deepEqual(changes().at(-1)!.body, {
        on: true,
        approved: [{ name: HEBREW, digest: "d2", side: "web" }],
      });
    },
  ));

void test("errors, skipped skills and kept copies are shown, and a copy comes back", () =>
  withSync(
    running({
      synced_at: new Date().toISOString(),
      error: "offline",
      skipped: [
        { name: "one", reason: "off" },
        { name: "two", reason: "web_off" },
        { name: "three", reason: "other" },
      ],
      copies: [
        {
          id: "c1",
          name: "old",
          side: "web",
          digest: "d1",
          trusted: true,
          kept_at: new Date().toISOString(),
        },
      ],
    }),
    async () => {
      assert.match(text(), /Last sync: /);
      assert.ok(text().includes(msg("settings.skills.sync.offline")));
      assert.match(text(), /one\u2069 is off in the web chat, so it was not added/);
      assert.match(
        text(),
        /two\u2069 is off only in the web chat. It is still active on this computer/,
      );
      assert.match(text(), /three\u2069 did not sync/);
      assert.match(text(), /From the web, /);
      await click("Restore old");
      assert.deepEqual(changes().at(-1), {
        call: "POST /local/skills-sync/copies/c1/restore",
        body: {},
      });
    },
  ));

void test("a kept version of another device shows the warning and sends its exact digest", () =>
  withSync(
    running({
      copies: [
        {
          ...version("c2", "deploy", { digest: "d2", replaces: "mine" }),
          side: "web",
          trusted: false,
          kept_at: new Date().toISOString(),
        },
      ],
    }),
    async () => {
      assert.ok(
        text().includes(`${iso("deploy")} is different from the version on this computer.`),
      );
      assert.ok(!button("Restore deploy"));
      await click("Add deploy to this computer");
      assert.deepEqual(changes().at(-1), {
        call: "POST /local/skills-sync/copies/c2/restore",
        body: { approved: "d2" },
      });
    },
  ));

void test("a state that cannot be read shows a retry and no usable switch", () =>
  withSync(
    OFF,
    async () => {
      assert.ok(text().includes(msg("settings.skills.sync.load_failed")));
      assert.ok(button(switchLabel())!.disabled);
      stateStatus = 200;
      await click(msg("settings.retry"));
      assert.ok(!text().includes(msg("settings.skills.sync.load_failed")));
      assert.ok(!button(switchLabel())!.disabled);
    },
    500,
  ));

void test("a waiting version shows its source, its files and their texts as plain text", () =>
  withSync(
    running({ waiting: [{ ...version("v-text", "deploy", { replaces: "mine" }), side: "web" }] }),
    async () => {
      const row = document.querySelector("li")!;
      assert.ok(
        text().includes(`${iso("deploy")} is different from the version on this computer.`),
      );
      assert.ok(text().includes(msg("settings.skills.sync.source_mac")));
      assert.match(text(), /commands that an agent runs on this computer/);
      const parts = [...row.querySelectorAll("li")].map((node) => node.textContent);
      assert.deepEqual(parts, [
        "Added <b>x</b>.sh<img src=x>\nrm",
        "Changed logo.binBinary file, not shown",
        "Removed old.md",
        "Added toolThis file can run and cannot be shown.",
        "Added late.mdThis file cannot be shown here.",
        "Added long.mdstartThe file is longer. This is only its start.",
        "Added empty.md",
        "Added binaryThis file can run and cannot be shown.",
      ]);
      // Another device chose the path, so its letters cannot turn it around.
      for (const path of row.querySelectorAll("li bdi"))
        assert.equal(path.getAttribute("dir"), "ltr");
      for (const file of row.querySelectorAll("li pre"))
        assert.equal(file.getAttribute("dir"), "auto");
      // A closed row would hide it.
      assert.ok(!row.querySelectorAll("li")[3]!.querySelector("details"));
      assert.ok(!row.querySelectorAll("li")[4]!.querySelector("details"));
      assert.ok(!row.querySelectorAll("li")[5]!.querySelector("details p"));
      assert.equal(row.querySelectorAll("img, b").length, 0);
      assert.ok(!row.querySelectorAll("li")[2]!.querySelector("details"));
      // The files belong to the digest that the button approves.
      assert.ok(
        requests.some(({ call }) => call === "GET /local/skills-sync/files/v-text?digest=d-v-text"),
      );
      await click("Add deploy to this computer");
      assert.deepEqual(changes().at(-1)!.body, {
        on: true,
        approved: [{ name: "deploy", digest: "d-v-text", side: "web" }],
      });
    },
    200,
    {
      "v-text": {
        replaces: "mine",
        files: [
          { path: "<b>x</b>.sh", change: "added", text: "<img src=x>\nrm", cut: false, runs: true },
          { path: "logo.bin", change: "changed", text: null },
          { path: "old.md", change: "removed", text: null },
          { path: "tool", change: "added", text: null, cut: true, runs: true },
          { path: "late.md", change: "added", text: null, cut: true, runs: false },
          { path: "long.md", change: "added", text: "start", cut: true, runs: false },
          { path: "empty.md", change: "added", text: "", cut: false, runs: false },
          { path: "binary", change: "added", text: null, cut: false, runs: true },
        ],
      },
    },
  ));

void test("the kept copies stay in reach while the sync is off", () => {
  const off = {
    on: false,
    copies: [
      { id: "c1", name: "deploy", side: "mac", kept_at: "2026-12-24T10:00:00Z", trusted: true },
      {
        ...version("c2", "release", { replaces: "mine" }),
        side: "web",
        kept_at: "2026-12-24T10:00:00Z",
        trusted: false,
      },
    ],
  };
  return withSync(off, async () => {
    assert.equal(checked(), "false");
    assert.ok(text().includes(msg("settings.skills.sync.copies")));
    assert.ok(!text().includes(msg("settings.skills.sync.never")));
    await click("Restore deploy");
    assert.deepEqual(changes().at(-1), {
      call: "POST /local/skills-sync/copies/c1/restore",
      body: {},
    });
    await click("Add release to this computer");
    assert.deepEqual(changes().at(-1), {
      call: "POST /local/skills-sync/copies/c2/restore",
      body: { approved: "d-c2" },
    });
    assert.equal(checked(), "false");
  });
});

void test("a version cannot be approved before its files are on the screen", () =>
  withSync(
    running({
      waiting: [
        { ...version("v-gone", "gone"), side: "web" },
        { ...version("v-moved", "moved"), side: "web" },
        { ...version("v-link", "linked", { replaces: null }), side: "web" },
      ],
    }),
    async () => {
      for (const name of ["gone", "moved", "linked"])
        assert.ok(button(`Add ${name} to this computer`)!.disabled, name);
      const failure = msg("settings.skills.sync.review_failed");
      assert.equal(text().split(failure).length, 3, "the failed read and the other folder state");
      assert.ok(!text().includes("moved text"));
      files["v-gone"] = added();
      await click(msg("settings.retry"));
      assert.ok(!button("Add gone to this computer")!.disabled);
    },
    200,
    {
      "v-moved": { ...added("moved text"), replaces: "other" },
      "v-link": { ...added(), replaces: null },
    },
  ));

void test("each source and each state of this Mac has its own true text", () =>
  withSync(
    running({
      waiting: [
        { ...version("s1", "one"), side: "web" },
        { ...version("s2", "two", { source: "this_mac", replaces: "mine" }), side: "web" },
        { ...version("s3", "three", { source: "api_token", replaces: null }), side: "web" },
      ],
      copies: [
        {
          ...version("s4", "four", { source: "later", replaces: "d-s4" }),
          side: "web",
          trusted: false,
          kept_at: new Date().toISOString(),
        },
      ],
    }),
    async () => {
      const rows = ["one", "two", "three", "four"].map(
        (name) => button(`Add ${name} to this computer`)!.closest("li")!.textContent!,
      );
      const risk = msg("settings.skills.sync.review_risk");
      const expected = [
        ["one\u2069 is not on this computer.", "source_mac", true],
        ["two\u2069 is different from the version on this computer.", "source_this_mac", true],
        ["three\u2069 cannot be added: an item with this name", "source_api_token", true],
        ["four\u2069 has the same files as on this computer.", "source_unknown", false],
      ] as const;
      expected.forEach(([state_, source, warns], index) => {
        assert.ok(rows[index]!.includes(state_), rows[index]);
        assert.ok(rows[index]!.includes(msg(`settings.skills.sync.${source}`)), rows[index]);
        assert.equal(rows[index]!.includes(risk), warns, rows[index]);
      });
    },
  ));

void test("a new version under an open view shows its own files before it can be approved", () => {
  const waiting = (digest: string) =>
    running({ waiting: [{ ...version("v-next", "deploy", { digest }), side: "web" }] });
  return withSync(
    waiting("d1"),
    async () => {
      assert.ok(text().includes("first text"));
      files["v-next"] = added("second text");
      state = waiting("d2");
      await poll();
      assert.ok(text().includes("second text") && !text().includes("first text"));
      const reads = requests.filter(({ call }) => call.includes("/files/v-next"));
      assert.deepEqual(
        reads.map(({ call }) => call),
        ["d1", "d2"].map((digest) => `GET /local/skills-sync/files/v-next?digest=${digest}`),
      );
      await click("Add deploy to this computer");
      assert.deepEqual(changes().at(-1)!.body, {
        on: true,
        approved: [{ name: "deploy", digest: "d2", side: "web" }],
      });
    },
    200,
    { "v-next": added("first text") },
  );
});

void test("an approval after an off in another window shows that the sync is off", () =>
  withSync(running({ waiting: [{ name: "deploy", digest: "d1", side: "mac" }] }), async () => {
    state = OFF;
    refusal = { status: 409, body: { detail: "The skills sync is off." } };
    await click("Send deploy anyway");
    assert.equal(changes().length, 1);
    assert.equal(checked(), "false");
    assert.ok(!text().includes("deploy"));
    assert.ok(document.querySelector('[role="alert"]'));
  }));

void test("one action at a time: every button, the switch and the poll wait for the answer", () =>
  withSync(
    running({
      waiting: [
        { name: "deploy", digest: "d1", side: "mac" },
        { ...version("w1", "web"), side: "web" },
      ],
      copies: [
        { id: "c1", name: "old", side: "mac", trusted: true, kept_at: new Date().toISOString() },
        {
          ...version("c2", "kept", { replaces: "mine" }),
          side: "web",
          trusted: false,
          kept_at: new Date().toISOString(),
        },
      ],
    }),
    async () => {
      const labels = [
        "Send deploy anyway",
        "Add web to this computer",
        "Restore old",
        "Add kept to this computer",
        switchLabel(),
      ];
      for (const label of labels) assert.ok(!button(label)!.disabled, label);
      let release = () => {};
      gate = new Promise((done) => (release = done));
      await click("Send deploy anyway");
      for (const label of labels) assert.ok(button(label)!.disabled, label);
      const before = reads();
      await poll();
      assert.equal(reads(), before, "no poll while an action runs");
      release();
      gate = null;
      await settle();
      assert.ok(!button(switchLabel())!.disabled);
      await poll();
      assert.ok(reads() > before, "the poll runs again");
    },
  ));

void test("the dialog waits for the answer, and a sync that is off is not polled", () =>
  withSync(OFF, async () => {
    const before = reads();
    await poll();
    assert.equal(reads(), before);
    await click(switchLabel());
    let release = () => {};
    gate = new Promise((done) => (release = done));
    await click(confirmLabel());
    assert.ok(button(confirmLabel())!.disabled);
    assert.ok(button(msg("settings.security.macs.cancel"))!.disabled);
    release();
    gate = null;
    await settle();
    assert.equal(checked(), "true");
  }));

void test("the read before the question shows its time, and the question ends it", (t) =>
  withSync(OFF, async () => {
    const line = () => document.querySelector('[role="progressbar"]');
    let release = () => {};
    gate = new Promise((done) => (release = done));
    await click(switchLabel());
    assert.equal(line(), null, "a short read shows no line");
    const realNow = performance.now.bind(performance);
    t.mock.method(performance, "now", () => realNow() + 6000);
    await React.act(async () => new Promise((done) => setTimeout(done, 600)));
    assert.ok(line());
    assert.ok(text().includes(msg("settings.skills.sync.comparing")));
    release();
    gate = null;
    await settle();
    assert.equal(line(), null);
    assert.ok(button(confirmLabel()));
  }));

void test("an answer for the former account shows nothing", () =>
  withSync(running({ waiting: [{ name: "deploy", digest: "d1", side: "mac" }] }), async () => {
    let release = () => {};
    gate = new Promise((done) => (release = done));
    refusal = { status: 503, body: { detail: "A secret of the former account" } };
    await click("Send deploy anyway");
    await React.act(async () => switchAccount("second"));
    release();
    gate = null;
    await settle();
    assert.ok(!text().includes("former account"));
    assert.ok(!document.querySelector('[role="alert"]'));
  }));

void test("the preview shows skills that cannot be sent, also without a skill to send", () =>
  withSync(OFF, async () => {
    const good = preview;
    preview = { status: 200, body: previewed([], [{ name: "big", reason: "too_large" }]) };
    await click(switchLabel());
    preview = good;
    assert.ok(text().includes(msg("settings.skills.sync.none")));
    assert.ok(text().includes(`${iso("big")} did not sync: it is too large`));
  }));

for (const [error, key] of [
  ["offline", "settings.skills.sync.offline"],
  ["failed", "settings.skills.sync.failed"],
  ["folder", "settings.skills.sync.folder"],
] as const)
  void test(`the error "${error}" has its own text`, () =>
    withSync(running({ error }), async () => {
      assert.ok(text().includes(msg(key)));
      assert.ok(text().includes(msg("settings.skills.sync.never")));
    }));

void test("each skip reason and a running sync have their own text", () => {
  const reasons = {
    link: "it is a link or holds one",
    too_large: "it is too large",
    full: "no room for more skills",
    unreadable: "its files cannot be read",
    other: "is not allowed",
    off: "was not added to this computer",
    web_off: "is off only in the web chat",
  };
  const skipped = Object.keys(reasons).map((reason) => ({ name: `n-${reason}`, reason }));
  return withSync(running({ syncing: true, skipped }), async () => {
    assert.ok(text().includes(msg("settings.skills.sync.running")));
    const rows = [...document.querySelectorAll("li")].map((row) => row.textContent!);
    Object.entries(reasons).forEach(([reason, part], index) => {
      assert.ok(rows[index]!.startsWith(iso(`n-${reason}`)), rows[index]);
      assert.ok(rows[index]!.includes(part), rows[index]);
    });
  });
});

void test("the folder path keeps its direction in the right-to-left languages", () => {
  for (const locale of ["he", "ar", "fa"] as const)
    assert.ok(
      buildActiveCatalog(locale)["settings.skills.sync.description"]!.includes(
        "(\u2066~/.claude/skills\u2069)",
      ),
      locale,
    );
});

void test("the switch for all says in every language that it covers plugins", () => {
  const plugins =
    /plugin|إضاف|افزونه|תוספ|प्लगइन|プラグイン|플러그인|плаг[иі]н|eklenti|外掛程式|插件/i;
  assert.equal(FULL_TRANSLATION_LOCALES.length, 17);
  for (const locale of FULL_TRANSLATION_LOCALES)
    assert.match(buildActiveCatalog(locale)["settings.skills.sync.description"]!, plugins, locale);
});

void test("copies of an account that is not connected show no name, only how to reach them", () =>
  withSync({ ...OFF, copies_hidden: true }, async () => {
    assert.ok(text().includes(msg("settings.skills.sync.copies")));
    assert.ok(text().includes(msg("settings.skills.sync.copies_hidden")));
    // On, and off again with an account that has no kept copy.
    await click(switchLabel());
    await click(confirmLabel());
    await click(switchLabel());
    assert.equal(checked(), "false");
    assert.ok(!text().includes(msg("settings.skills.sync.copies_hidden")));
  }));
