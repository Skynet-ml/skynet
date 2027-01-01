/*
 * node --test cannot load .tsx, so RepoTargetCard.render.test.ts runs this
 * file through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

import type { RepoDraft } from "../../lib/wizard-v2";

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
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  // The connect help dialog's focus trap walks the tree with a NodeFilter.
  NodeFilter: dom.window.NodeFilter,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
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
// The pickers scroll the marked row into view; jsdom has no layout to scroll.
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// GitHub is linked, but its branch and commit lists fail, so the branch is a typed field.
globalThis.fetch = (async (input: RequestInfo | URL) =>
  String(input).endsWith("/connectors")
    ? new Response(
        JSON.stringify({ connectors: [{ provider: "github", connected: true, status: "ok" }] }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      )
    : new Response("{}", { status: 500 })) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { RepoTargetCard, unlinkedRepoHost } = await import("./RepoTargetCard");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { SettingsModalProvider, useSettingsModal } = await import("@/features/settings");
const { toast } = await import("react-toastify");
const { expectedWait } = await import("@/shared/lib/wait-estimate");

// The latest Settings modal state, so a test can see what the card asked it to open.
let settings: ReturnType<typeof useSettingsModal> | null = null;
function SettingsProbe() {
  settings = useSettingsModal();
  return null;
}

after(() => dom.window.close());

const repo: RepoDraft = {
  provider: "github",
  repository: "owner/repo",
  branch: "",
  commit: "",
  editablePaths: [],
  setupCommand: "",
};

/** Type into an input as a user does. */
function type(input: HTMLInputElement, text: string) {
  const setter = Object.getOwnPropertyDescriptor(
    dom.window.HTMLInputElement.prototype,
    "value",
  )!.set!;
  setter.call(input, text);
  input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
}

/** Leave an input as a user does. */
function leave(input: HTMLInputElement) {
  input.dispatchEvent(new dom.window.FocusEvent("focusout", { bubbles: true }));
}

/** Render the card for this draft and wait for the connectors to load. */
async function mount(
  draft: RepoDraft,
  onChange: (next: RepoDraft) => void = () => {},
  objective = "",
  localFolders = false,
  issue: string | null = null,
) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => {
    root.render(
      // The app mounts this provider once at the root; the secrets header needs it.
      <SettingsModalProvider>
        <SettingsProbe />
        <TooltipProvider>
          <RepoTargetCard
            repo={draft}
            onChange={onChange}
            issue={issue}
            guided={false}
            seed={{ objective, scorerCode: "", cases: [] }}
            localFolders={localFolders}
          />
        </TooltipProvider>
      </SettingsModalProvider>,
    );
  });
  const unmount = async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
  return { container, unmount };
}

void test("a typed branch reaches the draft only on blur, and only when it changed", async () => {
  const sent: RepoDraft[] = [];
  const { container, unmount } = await mount(repo, (next) => sent.push(next));
  try {
    const input = container.querySelector<HTMLInputElement>("#v2-repo-branch");
    assert.ok(input, "no field #v2-repo-branch");
    // Each patch of another branch drops the draft files.
    await React.act(async () => type(input, "d"));
    await React.act(async () => type(input, "de"));
    assert.deepEqual(sent, []);
    await React.act(async () => type(input, ""));
    await React.act(async () => leave(input));
    assert.deepEqual(sent, []);
    await React.act(async () => type(input, "dev"));
    await React.act(async () => leave(input));
    assert.deepEqual(sent, [{ ...repo, branch: "dev" }]);
    assert.ok(container.querySelector("#v2-repo-commit"), "no field #v2-repo-commit");
    assert.ok(container.querySelector('[aria-controls="v2-repo-secrets-panel"]'));
  } finally {
    await unmount();
  }
});

void test("the commit picker filters its list by the search text", async () => {
  const shaA = "a".repeat(40);
  const shaB = "b".repeat(40);
  const plain = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("/commits?")
      ? new Response(
          JSON.stringify({
            commits: [
              { sha: shaA, title: "Fix the parser", date: null },
              { sha: shaB, title: "Add the scorer", date: null },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        )
      : plain(input)) as typeof fetch;
  const sent: RepoDraft[] = [];
  const { container, unmount } = await mount(repo, (next) => sent.push(next));
  try {
    const trigger = container.querySelector<HTMLButtonElement>("#v2-repo-commit");
    assert.ok(trigger, "no picker #v2-repo-commit");
    await React.act(async () => trigger.click());
    const search = document.querySelector<HTMLInputElement>(
      '[aria-controls="v2-repo-commit-list"]',
    );
    assert.ok(search, "the picker has no search box");
    const rows = () =>
      [...document.querySelectorAll('#v2-repo-commit-list [role="option"]')].map(
        (o) => o.textContent,
      );
    assert.equal(rows().length, 3);
    await React.act(async () => type(search, "scorer"));
    assert.deepEqual(rows(), ["bbbbbbbAdd the scorer"]);
    await React.act(async () => type(search, "zzz"));
    assert.deepEqual(rows(), []);
    // A listbox holds only options: the empty result is a status after it.
    assert.equal(document.querySelector("#v2-repo-commit-list")?.textContent, "");
    assert.match(
      document.querySelector('#v2-repo-commit-list + [role="status"]')?.textContent ?? "",
      /No match/,
    );
    // A commit row reads left to right in the RTL list too, as the trigger does.
    await React.act(async () => type(search, ""));
    const row = document.querySelector('#v2-repo-commit-list [data-index="1"] [dir="ltr"]');
    assert.ok(row, "a commit row sets no direction");
    await React.act(async () => type(search, "aaaaaaa"));
    await React.act(async () =>
      search.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
      ),
    );
    assert.deepEqual(sent, [{ ...repo, commit: shaA }]);
  } finally {
    await unmount();
    globalThis.fetch = plain;
  }
});

void test("arrow keys move through the branch picker, and Enter picks the marked row", async () => {
  const plain = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("/branches?")
      ? new Response(
          JSON.stringify({ default_branch: "main", branches: ["main", "dev", "release"] }),
          {
            status: 200,
            headers: { "Content-Type": "application/json" },
          },
        )
      : plain(input)) as typeof fetch;
  const sent: RepoDraft[] = [];
  const { container, unmount } = await mount(repo, (next) => sent.push(next));
  try {
    const trigger = container.querySelector<HTMLButtonElement>("#v2-repo-branch");
    assert.ok(trigger, "no picker #v2-repo-branch");
    const key = (input: HTMLInputElement, name: string) =>
      input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: name, bubbles: true }));
    const marked = () => document.querySelector("#v2-repo-branch-list .bg-accent")?.textContent;

    await React.act(async () => trigger.click());
    let search = document.querySelector<HTMLInputElement>('[aria-controls="v2-repo-branch-list"]');
    assert.ok(search, "the picker has no search box");
    assert.equal(marked(), "main");
    await React.act(async () => key(search!, "ArrowDown"));
    await React.act(async () => key(search!, "ArrowDown"));
    assert.equal(marked(), "release");
    await React.act(async () => key(search!, "ArrowUp"));
    assert.equal(marked(), "dev");
    assert.equal(search.getAttribute("aria-activedescendant"), "v2-repo-branch-opt-1");
    // The Enter that confirms IME input picks nothing.
    await React.act(async () =>
      search!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true }),
      ),
    );
    assert.deepEqual(sent, []);
    // Safari sends that Enter with isComposing false and keyCode 229.
    await React.act(async () =>
      search!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", keyCode: 229, bubbles: true }),
      ),
    );
    assert.deepEqual(sent, []);
    await React.act(async () => key(search!, "Enter"));
    assert.deepEqual(sent, [{ ...repo, branch: "dev", commit: "" }]);

    // ArrowDown then Enter picks the second row.
    sent.length = 0;
    await React.act(async () => trigger.click());
    search = document.querySelector<HTMLInputElement>('[aria-controls="v2-repo-branch-list"]');
    assert.ok(search, "the picker did not open again");
    await React.act(async () => key(search!, "ArrowDown"));
    await React.act(async () => key(search!, "Enter"));
    assert.deepEqual(sent, [{ ...repo, branch: "dev", commit: "" }]);
  } finally {
    await unmount();
    globalThis.fetch = plain;
  }
});

void test("opening the branch picker scrolls the marked row into view", async () => {
  const plain = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("/branches?")
      ? new Response(JSON.stringify({ default_branch: "main", branches: ["main", "dev"] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      : plain(input)) as typeof fetch;
  const scroll = dom.window.HTMLElement.prototype.scrollIntoView;
  const scrolled: Array<string | null> = [];
  dom.window.HTMLElement.prototype.scrollIntoView = function (this: HTMLElement) {
    scrolled.push(this.textContent);
  };
  const { container, unmount } = await mount(repo);
  try {
    const trigger = container.querySelector<HTMLButtonElement>("#v2-repo-branch");
    assert.ok(trigger, "no picker #v2-repo-branch");
    await React.act(async () => trigger.click());
    assert.ok(scrolled.includes("main"), "the marked row did not scroll into view");
  } finally {
    await unmount();
    dom.window.HTMLElement.prototype.scrollIntoView = scroll;
    globalThis.fetch = plain;
  }
});

void test("the closed branch picker opens on the arrow keys, and Home and End mark the ends", async () => {
  const plain = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("/branches?")
      ? new Response(
          JSON.stringify({ default_branch: "main", branches: ["main", "dev", "release"] }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        )
      : plain(input)) as typeof fetch;
  const sent: RepoDraft[] = [];
  const { container, unmount } = await mount(repo, (next) => sent.push(next));
  try {
    const trigger = container.querySelector<HTMLButtonElement>("#v2-repo-branch");
    assert.ok(trigger, "no picker #v2-repo-branch");
    const key = (target: HTMLElement, name: string) =>
      target.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: name, bubbles: true }));
    const search = () =>
      document.querySelector<HTMLInputElement>('[aria-controls="v2-repo-branch-list"]');
    const marked = () => document.querySelector("#v2-repo-branch-list .bg-accent")?.textContent;

    await React.act(async () => key(trigger, "ArrowDown"));
    assert.ok(search(), "ArrowDown did not open the picker");
    await React.act(async () => key(search()!, "End"));
    assert.equal(marked(), "release");
    await React.act(async () => key(search()!, "Home"));
    assert.equal(marked(), "main");
    await React.act(async () => key(search()!, "End"));
    await React.act(async () => key(search()!, "Enter"));
    assert.deepEqual(sent, [{ ...repo, branch: "release", commit: "" }]);
    assert.equal(search(), null, "Enter did not close the picker");

    await React.act(async () => key(trigger, "ArrowUp"));
    assert.ok(search(), "ArrowUp did not open the picker");
    await React.act(async () => key(search()!, "Escape"));
    assert.equal(search(), null, "Escape did not close the picker");
    await React.act(async () => key(trigger, "ArrowDown"));
    await React.act(async () => key(search()!, "Tab"));
    // A boolean check: a failed equal on a jsdom node prints its tree and does not finish.
    assert.ok(!search(), "Tab did not close the picker");

    // A typed letter opens the picker and searches for it, as a select jumps to it.
    await React.act(async () => key(trigger, "d"));
    assert.equal(search()?.value, "d");
    assert.equal(marked(), "dev");

    // A letter with no match: the status fills one frame after the popup opens, or a
    // screen reader would not announce it.
    await React.act(async () => key(search()!, "Escape"));
    const frames: FrameRequestCallback[] = [];
    const raf = globalThis.requestAnimationFrame;
    globalThis.requestAnimationFrame = (cb) => frames.push(cb);
    try {
      await React.act(async () => key(trigger, "z"));
    } finally {
      globalThis.requestAnimationFrame = raf;
    }
    const status = () =>
      document.querySelector('#v2-repo-branch-list + [role="status"]')?.textContent;
    assert.equal(status(), "");
    await React.act(async () => frames.forEach((cb) => cb(0)));
    assert.match(status() ?? "", /No match/);
  } finally {
    await unmount();
    globalThis.fetch = plain;
  }
});

void test("a pointer hover marks a row without scrolling the list", async () => {
  const plain = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("/branches?")
      ? new Response(
          JSON.stringify({ default_branch: "main", branches: ["main", "dev", "release"] }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        )
      : plain(input)) as typeof fetch;
  const scroll = dom.window.HTMLElement.prototype.scrollIntoView;
  const scrolled: Array<string | null> = [];
  dom.window.HTMLElement.prototype.scrollIntoView = function (this: HTMLElement) {
    scrolled.push(this.textContent);
  };
  const { container, unmount } = await mount(repo);
  try {
    const trigger = container.querySelector<HTMLButtonElement>("#v2-repo-branch");
    assert.ok(trigger, "no picker #v2-repo-branch");
    await React.act(async () => trigger.click());
    const marked = () => document.querySelector("#v2-repo-branch-list .bg-accent")?.textContent;
    const row = document.querySelector<HTMLElement>('#v2-repo-branch-list [data-index="2"]');
    assert.ok(row, "no third row");
    scrolled.length = 0;
    // A list that scrolls under a still pointer fires mouseover; it must not move the mark.
    await React.act(async () =>
      row.dispatchEvent(new dom.window.MouseEvent("mouseover", { bubbles: true })),
    );
    assert.equal(marked(), "main");
    await React.act(async () =>
      row.dispatchEvent(new dom.window.MouseEvent("pointermove", { bubbles: true })),
    );
    assert.equal(marked(), "release");
    assert.deepEqual(scrolled, [], "a hover scrolled the list");
    // The keys still scroll after a hover.
    const search = document.querySelector<HTMLInputElement>(
      '[aria-controls="v2-repo-branch-list"]',
    );
    await React.act(async () =>
      search!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }),
      ),
    );
    assert.deepEqual(scrolled, ["dev"]);
    // A new filter keeps row 0 marked; the list still scrolls back to it.
    await React.act(async () =>
      search!.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Home", bubbles: true }),
      ),
    );
    scrolled.length = 0;
    await React.act(async () => type(search!, "e"));
    assert.deepEqual(scrolled, ["dev"]);
  } finally {
    await unmount();
    dom.window.HTMLElement.prototype.scrollIntoView = scroll;
    globalThis.fetch = plain;
  }
});

void test("picking the current branch again keeps the chosen commit", async () => {
  const plain = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("/branches?")
      ? new Response(JSON.stringify({ default_branch: "main", branches: ["main", "dev"] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      : plain(input)) as typeof fetch;
  const sent: RepoDraft[] = [];
  const { container, unmount } = await mount(
    { ...repo, branch: "main", commit: "abc1234" },
    (next) => sent.push(next),
  );
  try {
    const trigger = container.querySelector<HTMLButtonElement>("#v2-repo-branch");
    assert.ok(trigger, "no picker #v2-repo-branch");
    await React.act(async () => trigger.click());
    const search = document.querySelector<HTMLInputElement>(
      '[aria-controls="v2-repo-branch-list"]',
    );
    assert.ok(search, "the picker has no search box");
    await React.act(async () =>
      search.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
      ),
    );
    assert.deepEqual(sent, []);
  } finally {
    await unmount();
    globalThis.fetch = plain;
  }
});

void test("the branch picker's popup and list carry the field label as their name", async () => {
  const plain = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    String(input).includes("/branches?")
      ? new Response(JSON.stringify({ default_branch: "main", branches: ["main"] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      : plain(input)) as typeof fetch;
  const { container, unmount } = await mount(repo);
  try {
    const trigger = container.querySelector<HTMLButtonElement>("#v2-repo-branch");
    assert.ok(trigger, "no picker #v2-repo-branch");
    assert.equal(trigger.getAttribute("aria-haspopup"), "dialog");
    // The name reads the label, then the chosen value on the button.
    assert.equal(trigger.getAttribute("aria-labelledby"), "v2-repo-branch-label v2-repo-branch");
    assert.ok(container.querySelector("#v2-repo-branch-label"), "no field label id");
    await React.act(async () => trigger.click());
    assert.equal(
      document.querySelector('[role="dialog"]')?.getAttribute("aria-labelledby"),
      "v2-repo-branch-label",
    );
    assert.equal(
      document.querySelector("#v2-repo-branch-list")?.getAttribute("aria-labelledby"),
      "v2-repo-branch-label",
    );
  } finally {
    await unmount();
    globalThis.fetch = plain;
  }
});

void test("the secrets field waits for a repository, unless the draft already holds secrets", async () => {
  const secretsToggle = (root: HTMLElement) =>
    root.querySelector('button[aria-controls="v2-repo-secrets-panel"]');
  const secret = { name: "API_KEY", value: "", allowedHosts: "" };
  const cases: Array<[string, RepoDraft, boolean]> = [
    ["no repository and no secrets", { ...repo, repository: "" }, false],
    ["a picked repository", repo, true],
    [
      "no repository but secrets in the draft",
      { ...repo, repository: "", secrets: [secret] },
      true,
    ],
  ];
  for (const [name, draft, shows] of cases) {
    const { container, unmount } = await mount(draft);
    try {
      assert.equal(Boolean(secretsToggle(container)), shows, name);
    } finally {
      await unmount();
    }
  }
  // The folder card: the field waits for a picked folder in the same way.
  const folderCases: Array<[string, RepoDraft, boolean]> = [
    ["no folder and no secrets", { ...repo, repository: "", localPath: "" }, false],
    ["a picked folder", { ...repo, repository: "", localPath: "/Users/me/app" }, true],
    [
      "no folder but secrets in the draft",
      { ...repo, repository: "", localPath: "", secrets: [secret] },
      true,
    ],
  ];
  await asDesktop({ pickFolder: async () => null }, true, async () => {
    for (const [name, draft, shows] of folderCases) {
      const { container, unmount } = await mount(draft, () => {}, "", true);
      try {
        assert.ok(container.querySelector("#v2-repo-folder-path"), `${name}: no folder card`);
        assert.equal(Boolean(secretsToggle(container)), shows, name);
      } finally {
        await unmount();
      }
    }
  });
});

void test("branch and commit wait until a repository is picked", async () => {
  const { container, unmount } = await mount({ ...repo, repository: "" });
  try {
    assert.equal(container.querySelector("#v2-repo-branch"), null);
    assert.equal(container.querySelector("#v2-repo-commit"), null);
  } finally {
    await unmount();
  }
});

void test("an empty draft picks the source, then the host, with nothing preselected", async () => {
  const empty: RepoDraft = { ...repo, provider: undefined, repository: "" };
  const sent: RepoDraft[] = [];
  const { container, unmount } = await mount(empty, (next) => sent.push(next));
  try {
    assert.equal(container.querySelector('[role="radio"]'), null);
    const cards = [...container.querySelectorAll<HTMLButtonElement>("button[aria-pressed]")];
    assert.equal(cards.length, 2);
    await React.act(async () => cards[0]!.click());
    // Both source cards stay after the pick, so the user can switch back.
    assert.equal(container.querySelectorAll("button[aria-pressed]").length, 2);
    assert.equal(cards[0]!.getAttribute("aria-pressed"), "true");
    const hosts = [...container.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
    assert.equal(hosts.length, 2);
    assert.ok(hosts.every((h) => h.getAttribute("aria-checked") === "false"));
    // GitHub is linked, so the pick sets the host and starts no sign-in.
    await React.act(async () => hosts[0]!.click());
    assert.deepEqual(sent, [
      { ...empty, provider: "github", branch: "", commit: "", createdBySkynet: false },
    ]);
    assert.equal(hosts[0]!.getAttribute("aria-checked"), "true");
  } finally {
    await unmount();
  }
});

void test("Create new offers every host, starts no sign-in, and signs in to an unlinked pick", async () => {
  const linkedFetch = globalThis.fetch;
  const calls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    calls.push(String(input));
    return String(input).endsWith("/connectors")
      ? new Response(JSON.stringify({ connectors: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      : new Response("{}", { status: 500 });
  }) as typeof fetch;
  const empty: RepoDraft = { ...repo, provider: undefined, repository: "" };
  const { container, unmount } = await mount(empty);
  try {
    const cards = [...container.querySelectorAll<HTMLButtonElement>("button[aria-pressed]")];
    await React.act(async () => cards[1]!.click());
    assert.equal(cards[1]!.getAttribute("aria-pressed"), "true");
    assert.deepEqual(
      calls.filter((url) => !url.endsWith("/connectors")),
      [],
    );
    const hosts = [...container.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
    assert.equal(hosts.length, 2);
    assert.ok(hosts.every((h) => h.getAttribute("aria-checked") === "false"));
    assert.deepEqual(
      hosts.map((h) => h.disabled),
      [false, false],
    );
    assert.equal(container.querySelector("#v2-repo-new-name"), null);
    // GitLab is not linked, so picking it starts its sign-in.
    await React.act(async () => hosts[1]!.click());
    assert.ok(calls.some((url) => url.endsWith("/connectors/gitlab/oauth/start")));
  } finally {
    await unmount();
    globalThis.fetch = linkedFetch;
  }
});

void test("Create new reopens on the host the user signed in to", async () => {
  const linkedFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) =>
    new Response(
      JSON.stringify(
        String(input).endsWith("/connectors")
          ? { connectors: [] }
          : { authorize_url: "about:blank" },
      ),
      { status: 200, headers: { "Content-Type": "application/json" } },
    )) as typeof fetch;
  const empty: RepoDraft = { ...repo, provider: undefined, repository: "" };
  try {
    const first = await mount(empty);
    try {
      const cards = [
        ...first.container.querySelectorAll<HTMLButtonElement>("button[aria-pressed]"),
      ];
      await React.act(async () => cards[1]!.click());
      const hosts = [...first.container.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
      await React.act(async () => hosts[1]!.click());
    } finally {
      await first.unmount();
    }
    const back = await mount(empty);
    try {
      assert.deepEqual(
        [...back.container.querySelectorAll("button[aria-pressed]")].map((c) =>
          c.getAttribute("aria-pressed"),
        ),
        ["false", "true"],
      );
      const hosts = [...back.container.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
      assert.deepEqual(
        hosts.map((h) => h.getAttribute("aria-checked")),
        ["false", "true"],
      );
      assert.equal(dom.window.sessionStorage.getItem("skynet.submit.repo-new-host.v1"), null);
    } finally {
      await back.unmount();
    }
  } finally {
    globalThis.fetch = linkedFetch;
    dom.window.sessionStorage.clear();
  }
});

for (const host of ["gitlab"] as const) {
  void test(`a linked ${host} account creates the new repository on ${host}`, async () => {
    const linkedFetch = globalThis.fetch;
    const posts: Array<{ url: string; body: unknown }> = [];
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/connectors"))
        return new Response(
          JSON.stringify({ connectors: [{ provider: host, connected: true, status: "ok" }] }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      if (init?.method === "POST") {
        posts.push({ url, body: JSON.parse(String(init.body)) });
        return new Response(
          JSON.stringify({
            full_name: "alice/app",
            default_branch: "main",
            commit: "a".repeat(40),
          }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 500 });
    }) as typeof fetch;
    const empty: RepoDraft = { ...repo, provider: undefined, repository: "" };
    const sent: RepoDraft[] = [];
    const { container, unmount } = await mount(empty, (next) => sent.push(next), "Sort fast.");
    try {
      const cards = [...container.querySelectorAll<HTMLButtonElement>("button[aria-pressed]")];
      await React.act(async () => cards[1]!.click());
      const hosts = [...container.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
      await React.act(async () => hosts[host === "gitlab" ? 1 : 2]!.click());
      const name = container.querySelector<HTMLInputElement>("#v2-repo-new-name");
      assert.ok(name, "no field #v2-repo-new-name");
      await React.act(async () => type(name, "app"));
      const create = [...container.querySelectorAll<HTMLButtonElement>("button")].find((b) =>
        b.textContent?.includes("Create repository"),
      );
      assert.ok(create && !create.disabled, "the Create button is not enabled");
      await React.act(async () => create.click());
      assert.equal(posts.length, 1);
      assert.ok(posts[0]!.url.endsWith(`/connectors/${host}/repos`), posts[0]!.url);
      assert.deepEqual(posts[0]!.body, {
        name: "app",
        private: true,
        objective: "Sort fast.",
        scorer_code: null,
        cases: null,
      });
      // The run pushes candidate branches only to GitHub, so this is not marked as created by Skynet.
      assert.deepEqual(sent.at(-1), {
        ...empty,
        provider: host,
        repository: "alice/app",
        branch: "main",
        commit: "",
        createdBySkynet: false,
      });
    } finally {
      await unmount();
      globalThis.fetch = linkedFetch;
    }
  });
}

void test("after a pick both source cards stay and there is no back button", async () => {
  const empty: RepoDraft = { ...repo, provider: undefined, repository: "" };
  const { container, unmount } = await mount(empty);
  try {
    const cards = () => [...container.querySelectorAll<HTMLButtonElement>("button[aria-pressed]")];
    await React.act(async () => cards()[1]!.click());
    assert.equal(cards().length, 2);
    assert.deepEqual(
      cards().map((c) => c.getAttribute("aria-pressed")),
      ["false", "true"],
    );
    assert.ok(container.querySelector('[role="radio"]'), "no host picker");
    assert.ok(
      ![...container.querySelectorAll("button")].some((b) => b.textContent === "Back"),
      "a back button is still shown",
    );
    await React.act(async () => cards()[0]!.click());
    assert.deepEqual(
      cards().map((c) => c.getAttribute("aria-pressed")),
      ["true", "false"],
    );
  } finally {
    await unmount();
  }
});

// SKY-1016: the icon tile animates only on the user's pick, and no card shows a check mark.
void test("a picked source card sends one ring, and a card chosen at mount does not", async () => {
  const empty: RepoDraft = { ...repo, provider: undefined, repository: "" };
  const { container, unmount } = await mount(empty);
  try {
    const cards = () => [...container.querySelectorAll<HTMLButtonElement>("button[aria-pressed]")];
    const rings = (card: Element) => card.querySelectorAll('[class*="choice-tile-ring"]').length;
    assert.deepEqual(cards().map(rings), [0, 0]);
    await React.act(async () => cards()[1]!.click());
    assert.deepEqual(cards().map(rings), [0, 1]);
    await React.act(async () => cards()[0]!.click());
    assert.deepEqual(cards().map(rings), [1, 0]);
    // The tile icon is the only icon on a source card: no check mark.
    assert.deepEqual(
      cards().map((c) => [...c.querySelectorAll("svg")].every((svg) => svg.closest('[class*="size-11"]'))),
      [true, true],
    );
  } finally {
    await unmount();
  }
  const chosen = await mount(repo);
  try {
    const cards = [...chosen.container.querySelectorAll("button[aria-pressed]")];
    assert.ok(cards.some((c) => c.getAttribute("aria-pressed") === "true"), "no chosen card");
    assert.equal(chosen.container.querySelectorAll('[class*="choice-tile-ring"]').length, 0);
    assert.equal(chosen.container.querySelectorAll('[class*="choice-tile-pop"]').length, 0);
  } finally {
    await chosen.unmount();
  }
});

// SKY-993: the "Pick a folder" source in the desktop app.
type Bridge = {
  pickFolder?: (start?: string, reader?: string) => Promise<string | null>;
  createFolder?: (name: string, reader?: string) => Promise<string | null>;
  wslEngine?: { state: () => Promise<{ running: string | null }> };
};
const win = dom.window as unknown as { __APP_ENV__?: unknown; skynetDesktop?: Bridge };

/** Run the body as the desktop app with this folder bridge, then restore the browser. */
async function asDesktop(bridge: Bridge | undefined, localMode: boolean, body: () => Promise<void>) {
  win.__APP_ENV__ = localMode ? { localMode: true } : undefined;
  win.skynetDesktop = bridge;
  try {
    await body();
  } finally {
    delete win.__APP_ENV__;
    delete win.skynetDesktop;
  }
}

/** The card with its draft kept in state, as the wizard keeps it. */
function Controlled({ start, sent }: { start: RepoDraft; sent: RepoDraft[] }) {
  const [draft, setDraft] = React.useState(start);
  return (
    <SettingsModalProvider>
      <SettingsProbe />
      <TooltipProvider>
        <RepoTargetCard
          repo={draft}
          onChange={(next) => {
            sent.push(next);
            setDraft(next);
          }}
          issue={null}
          guided={false}
          seed={{ objective: "", scorerCode: "", cases: [] }}
          localFolders
        />
      </TooltipProvider>
    </SettingsModalProvider>
  );
}

void test("removing a restored draft's last secret keeps the field", async () => {
  const secret = { name: "API_KEY", value: "", allowedHosts: "" };
  const sent: RepoDraft[] = [];
  const { container, unmount } = await mountControlled(
    { ...repo, repository: "", secrets: [secret] },
    sent,
  );
  try {
    const remove = container.querySelector<HTMLButtonElement>('button[aria-label="Remove secret"]');
    assert.ok(remove, "no remove button");
    await React.act(async () => remove.click());
    assert.deepEqual(sent.at(-1)?.secrets, []);
    assert.ok(
      container.querySelector('button[aria-controls="v2-repo-secrets-panel"]'),
      "the field unmounted",
    );
  } finally {
    await unmount();
  }
});

void test("only a draft's secrets with no repository keep the field, until a repository is picked", async () => {
  const secret = { name: "API_KEY", value: "", allowedHosts: "" };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = (draft: RepoDraft) =>
    React.act(async () =>
      root.render(
        <SettingsModalProvider>
          <TooltipProvider>
            <RepoTargetCard
              repo={draft}
              onChange={() => {}}
              issue={null}
              guided={false}
              seed={{ objective: "", scorerCode: "", cases: [] }}
              localFolders={false}
            />
          </TooltipProvider>
        </SettingsModalProvider>,
      ),
    );
  const field = () => container.querySelector('button[aria-controls="v2-repo-secrets-panel"]');
  try {
    // A secret added with a repository picked does not keep the field.
    await render({ ...repo, secrets: [secret] });
    await render({ ...repo, secrets: [] });
    await render({ ...repo, repository: "", secrets: [] });
    assert.ok(!field(), "an added secret kept the field");
    // A draft's secrets with no repository keep it until a repository is picked.
    await render({ ...repo, repository: "", secrets: [secret] });
    await render({ ...repo, repository: "", secrets: [] });
    assert.ok(field(), "the field went with the draft's last secret");
    await render({ ...repo, secrets: [] });
    await render({ ...repo, repository: "", secrets: [] });
    assert.ok(!field(), "the field stayed after a repository was picked");
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("a repository the agent writes after the card opened selects its source card", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = (draft: RepoDraft) =>
    React.act(async () =>
      root.render(
        <SettingsModalProvider>
          <TooltipProvider>
            <RepoTargetCard
              repo={draft}
              onChange={() => {}}
              issue={null}
              guided={false}
              seed={{ objective: "", scorerCode: "", cases: [] }}
              localFolders={false}
            />
          </TooltipProvider>
        </SettingsModalProvider>,
      ),
    );
  const pressed = () =>
    sourceCards(container).filter((card) => card.getAttribute("aria-pressed") === "true");
  try {
    const { provider: _host, ...empty } = { ...repo, repository: "" };
    await render(empty);
    assert.equal(pressed().length, 0, "a blank draft selected a source");
    await render(repo);
    assert.equal(pressed().length, 1, "the agent's repository selected no source");
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
});

async function mountControlled(start: RepoDraft, sent: RepoDraft[]) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<Controlled start={start} sent={sent} />));
  return {
    container,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

const sourceCards = (container: HTMLElement) => [
  ...container.querySelectorAll<HTMLButtonElement>("button[aria-pressed]"),
];
const buttonWithText = (container: HTMLElement, text: string) =>
  [...container.querySelectorAll<HTMLButtonElement>("button")].find((b) =>
    b.textContent?.includes(text),
  );

void test("the folder source shows only in the desktop app, for a run on this computer", async () => {
  const bridge: Bridge = { pickFolder: async () => null };
  for (const [hasBridge, localMode, localFolders, expected] of [
    [false, false, true, 2],
    [true, false, true, 2],
    [false, true, true, 2],
    [true, true, false, 2],
    [true, true, true, 3],
  ] as const) {
    await asDesktop(hasBridge ? bridge : undefined, localMode, async () => {
      const { container, unmount } = await mount(repo, () => {}, "", localFolders);
      try {
        assert.equal(
          sourceCards(container).length,
          expected,
          `bridge=${hasBridge} localMode=${localMode} localFolders=${localFolders}`,
        );
      } finally {
        await unmount();
      }
    });
  }
});

void test("Choose folder sets the picked path, drops the git fields and shows the path", async () => {
  const picks: string[] = [];
  const calls: string[] = [];
  const linkedFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    calls.push(String(input));
    return linkedFetch(input);
  }) as typeof fetch;
  const bridge: Bridge = {
    pickFolder: async (_start, reader) => {
      picks.push(String(reader));
      return "/Users/me/app";
    },
  };
  await asDesktop(bridge, true, async () => {
    const sent: RepoDraft[] = [];
    const { container, unmount } = await mountControlled(
      { ...repo, branch: "dev", commit: "a".repeat(40), createdBySkynet: true },
      sent,
    );
    try {
      await React.act(async () => sourceCards(container)[2]!.click());
      const choose = container.querySelector<HTMLButtonElement>(
        'button[aria-describedby="v2-repo-folder-path"]',
      );
      assert.ok(choose, "no Choose folder button");
      calls.length = 0;
      await React.act(async () => choose.click());
      // Skynet on this computer reads the folder, also while the engine runs in WSL.
      assert.deepEqual(picks, ["computer"]);
      const last = sent.at(-1)!;
      assert.equal(last.localPath, "/Users/me/app");
      assert.equal("provider" in last, false);
      assert.equal(last.repository, "");
      assert.equal(last.branch, "");
      assert.equal(last.commit, "");
      assert.equal(last.createdBySkynet, false);
      const path = container.querySelector("#v2-repo-folder-path");
      assert.equal(path?.getAttribute("aria-live"), "polite");
      assert.ok(path?.textContent?.includes("/Users/me/app"));
      // A folder source reads no branch, commit or file list from a repository host.
      // It reads only the names in the folder's .env (SKY-994).
      assert.deepEqual(
        calls.filter((url) => !url.endsWith("/connectors") && !url.includes("/secrets/local-env?")),
        [],
      );
    } finally {
      await unmount();
      globalThis.fetch = linkedFetch;
    }
  });
});

const offline = async () => {
  throw new Error("no answer");
};
for (const [name, state, taken] of [
  ["without an engine in Linux", undefined, false],
  ["while the engine runs in Windows", async () => ({ running: null }), false],
  ["of another system", async () => ({ running: "Debian" }), false],
  ["when the app gives no answer", offline, false],
  ["of the system that runs the engine", async () => ({ running: "ubuntu" }), true],
] as const)
  void test(`a run ${taken ? "takes" : "does not take"} a folder of Linux ${name}`, async () => {
    const said: string[] = [];
    const showError = toast.error;
    toast.error = ((text: unknown) => (said.push(String(text)), 1)) as typeof toast.error;
    const path = "\\\\wsl.localhost\\Ubuntu\\home\\me\\app";
    const bridge: Bridge = { pickFolder: async () => path, ...(state && { wslEngine: { state } }) };
    try {
      await asDesktop(bridge, true, async () => {
        const sent: RepoDraft[] = [];
        const { container, unmount } = await mountControlled({ ...repo, repository: "" }, sent);
        try {
          await React.act(async () => sourceCards(container)[2]!.click());
          await React.act(async () =>
            container
              .querySelector<HTMLButtonElement>('button[aria-describedby="v2-repo-folder-path"]')!
              .click(),
          );
          assert.equal(said.length, taken ? 0 : 1);
          assert.equal(sent.at(-1)?.localPath || null, taken ? path : null);
        } finally {
          await unmount();
        }
      });
    } finally {
      toast.error = showError;
    }
  });

void test("New folder calls createFolder with the typed name and uses its path", async () => {
  const names: string[] = [];
  const bridge: Bridge = {
    pickFolder: async () => null,
    createFolder: async (name, reader) => {
      names.push(`${reader}:${name}`);
      return `/Users/me/Documents/Skynet/${name}`;
    },
  };
  await asDesktop(bridge, true, async () => {
    const sent: RepoDraft[] = [];
    const { container, unmount } = await mountControlled({ ...repo, repository: "" }, sent);
    try {
      // "Create a new folder" is its own card, below "Pick a folder".
      assert.equal(sourceCards(container).length, 4);
      await React.act(async () => sourceCards(container)[3]!.click());
      assert.equal(container.querySelector("#v2-repo-folder-path"), null);
      const input = container.querySelector<HTMLInputElement>("#v2-repo-folder-name");
      assert.ok(input, "no field #v2-repo-folder-name");
      await React.act(async () => type(input, " my-app "));
      await React.act(async () => buttonWithText(container, "Create folder")!.click());
      assert.deepEqual(names, ["computer:my-app"]);
      assert.equal(sent.at(-1)!.localPath, "/Users/me/Documents/Skynet/my-app");
      // The card then shows the new folder as the picked one.
      assert.equal(sourceCards(container)[2]!.getAttribute("aria-pressed"), "true");
      assert.ok(
        container.querySelector("#v2-repo-folder-path")?.textContent?.includes("Skynet/my-app"),
      );
    } finally {
      await unmount();
    }
  });
});

void test("a cancelled folder pick changes nothing", async () => {
  const bridge: Bridge = { pickFolder: async () => null, createFolder: async () => null };
  await asDesktop(bridge, true, async () => {
    const sent: RepoDraft[] = [];
    const { container, unmount } = await mountControlled({ ...repo, localPath: "/Users/me/old" }, sent);
    try {
      // A folder draft opens on the folder source.
      assert.equal(sourceCards(container)[2]!.getAttribute("aria-pressed"), "true");
      const choose = container.querySelector<HTMLButtonElement>(
        'button[aria-describedby="v2-repo-folder-path"]',
      )!;
      await React.act(async () => choose.click());
      assert.deepEqual(sent, []);
      assert.ok(container.querySelector("#v2-repo-folder-path")?.textContent?.includes("/Users/me/old"));
    } finally {
      await unmount();
    }
  });
});

void test("a look at the folder card keeps the git repository and its branch", async () => {
  const bridge: Bridge = { pickFolder: async () => null };
  await asDesktop(bridge, true, async () => {
    const sent: RepoDraft[] = [];
    const { container, unmount } = await mountControlled({ ...repo, branch: "dev" }, sent);
    try {
      await React.act(async () => sourceCards(container)[2]!.click());
      assert.equal(sourceCards(container)[2]!.getAttribute("aria-pressed"), "true");
      assert.ok(container.querySelector("#v2-repo-folder-path"), "no folder panel");
      await React.act(async () => sourceCards(container)[0]!.click());
      assert.equal(sourceCards(container)[0]!.getAttribute("aria-pressed"), "true");
      assert.deepEqual(sent, []);
    } finally {
      await unmount();
    }
  });
});

void test("a folder draft without the folder card asks for a repository instead", async () => {
  const { container, unmount } = await mount(
    { ...repo, localPath: "" },
    () => {},
    "",
    false,
    "submit.v2.repo.issue.local_path",
  );
  try {
    assert.equal(sourceCards(container).length, 2);
    const status = container.querySelector('[role="status"]');
    assert.ok(status?.textContent?.includes("Choose a repository"), status?.textContent ?? "no status");
  } finally {
    await unmount();
  }
});

void test("a new folder hides the last folder's .env preview while its read waits or fails (SKY-994)", async () => {
  for (const second of ["pending", "rejected"] as const) {
    const bridge: Bridge = { pickFolder: async () => "/Users/me/b" };
    const linkedFetch = globalThis.fetch;
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      const url = String(input);
      if (!url.includes("/secrets/local-env?")) return linkedFetch(input);
      const path = new URL(url, "https://api.example.test").searchParams.get("path");
      if (path === "/Users/me/b") {
        if (second === "rejected") throw new TypeError("network down");
        return new Promise<Response>(() => {});
      }
      return new Response(
        JSON.stringify({
          status: "found",
          entries: [{ name: "NEW_KEY", clash: false }],
          skipped: [{ line: 4, name: "MY-KEY", reason: "invalid_name" }],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }) as typeof fetch;
    await asDesktop(bridge, true, async () => {
      const sent: RepoDraft[] = [];
      const { container, unmount } = await mountControlled({ ...repo, localPath: "/Users/me/a" }, sent);
      try {
        await React.act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
        assert.ok((container.textContent ?? "").includes("Skipped .env lines"), "no preview for folder A");
        const choose = container.querySelector<HTMLButtonElement>('button[aria-describedby="v2-repo-folder-path"]');
        assert.ok(choose, "no Choose folder button");
        await React.act(async () => {
          choose.click();
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
        assert.equal(sent.at(-1)!.localPath, "/Users/me/b");
        assert.ok(!(container.textContent ?? "").includes("Skipped .env lines"), `${second}: folder A preview stays`);
      } finally {
        await unmount();
        globalThis.fetch = linkedFetch;
      }
    });
  }
});

void test("the folder card keeps a run-start .env clash pick when the preview finds no file (SKY-994)", async () => {
  const bridge: Bridge = { pickFolder: async () => null };
  const linkedFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    if (!url.includes("/secrets/local-env?")) return linkedFetch(input);
    return new Response(JSON.stringify({ status: "missing", entries: [], skipped: [] }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
  await asDesktop(bridge, true, async () => {
    const sent: RepoDraft[] = [];
    const { container, unmount } = await mountControlled(
      { ...repo, localPath: "/Users/me/app", envClashes: ["DB_URL"] },
      sent,
    );
    try {
      await React.act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      assert.ok(!sent.some((draft) => (draft.envClashes ?? []).length === 0), "the preview dropped the clash");
      const text = container.textContent ?? "";
      assert.ok(text.includes("DB_URL"));
      assert.ok(buttonWithText(container, "Keep saved"), "no Keep saved choice");
      const use = buttonWithText(container, "Use .env");
      assert.ok(use, "no Use .env choice");
      assert.ok(text.includes("Pick Keep saved or Use .env for: DB_URL."), "no undecided notice");
      await React.act(async () => use.click());
      assert.deepEqual(sent.at(-1)!.envChoices, { DB_URL: "use" });
    } finally {
      await unmount();
      globalThis.fetch = linkedFetch;
    }
  });
});

void test("the folder card asks to pick a folder again when the app did not pick it (SKY-1007)", async () => {
  const bridge: Bridge = { pickFolder: async () => null };
  const linkedFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    if (!url.includes("/secrets/local-env?")) return linkedFetch(input);
    return new Response(JSON.stringify({ status: "not_picked", entries: [], skipped: [] }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
  await asDesktop(bridge, true, async () => {
    const { container, unmount } = await mountControlled({ ...repo, localPath: "/Users/me/app" }, []);
    try {
      await React.act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      assert.ok((container.textContent ?? "").includes("Pick the folder again."), "no pick-again notice");
    } finally {
      await unmount();
      globalThis.fetch = linkedFetch;
    }
  });
});

void test("the folder card lists .env clashes and a pick goes into the draft (SKY-994)", async () => {
  const bridge: Bridge = { pickFolder: async () => null };
  const linkedFetch = globalThis.fetch;
  const previews: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    if (!url.includes("/secrets/local-env?")) return linkedFetch(input);
    previews.push(new URL(url, "https://api.example.test").searchParams.get("path") ?? "");
    return new Response(
      JSON.stringify({
        status: "found",
        entries: [
          { name: "DB_URL", clash: true },
          { name: "NEW_KEY", clash: false },
        ],
        skipped: [{ line: 4, name: "MY-KEY", reason: "invalid_name" }],
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    );
  }) as typeof fetch;
  await asDesktop(bridge, true, async () => {
    const sent: RepoDraft[] = [];
    const { container, unmount } = await mountControlled({ ...repo, localPath: "/Users/me/app" }, sent);
    try {
      await React.act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      assert.deepEqual(previews, ["/Users/me/app"]);
      assert.deepEqual(sent.at(-1)!.envClashes, ["DB_URL"]);
      assert.deepEqual(sent.at(-1)!.envChoices, {});
      const text = container.textContent ?? "";
      assert.ok(text.includes("DB_URL"));
      assert.ok(text.includes("4 (MY-KEY)"));
      const use = buttonWithText(container, "Use .env");
      assert.ok(use, "no Use .env choice");
      assert.ok(buttonWithText(container, "Keep saved"), "no Keep saved choice");
      assert.ok(text.includes("Pick Keep saved or Use .env for: DB_URL."), "no undecided notice");
      await React.act(async () => use.click());
      assert.deepEqual(sent.at(-1)!.envChoices, { DB_URL: "use" });
      assert.ok(!(container.textContent ?? "").includes("Pick Keep saved or Use .env for:"));
      // The same preview again changes nothing, so the draft does not loop.
      const count = sent.length;
      await React.act(async () => {
        dom.window.dispatchEvent(new dom.window.Event("saved-secrets-changed"));
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      assert.equal(previews.length, 2);
      assert.equal(sent.length, count);
    } finally {
      await unmount();
      globalThis.fetch = linkedFetch;
    }
  });
});

// SKY-1265: the Mac links no repository host, and refuses a pasted token for one.
// A host pick there says so, opens no Settings paste field, and starts nothing.
void test("the Mac app explains that it links no host, and opens no Settings", async () => {
  const linkedFetch = globalThis.fetch;
  const showInfo = toast.info;
  const infos: string[] = [];
  toast.info = ((text: unknown) => {
    infos.push(String(text));
    return "";
  }) as typeof toast.info;
  const calls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    const ok = url.endsWith("/connectors");
    const body = ok
      ? {
          connectors: [
            { provider: "gitlab", connected: false, status: null, oauth_available: false },
          ],
        }
      : {};
    return new Response(JSON.stringify(body), {
      status: ok ? 200 : 500,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
  try {
    await asDesktop(undefined, true, async () => {
      const { container, unmount } = await mount({ ...repo, provider: undefined, repository: "" });
      try {
        await React.act(async () => sourceCards(container)[0]!.click());
        const hosts = [...container.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
        await React.act(async () => hosts[1]!.click());
        assert.ok(!calls.some((url) => url.includes("/oauth/start") || url.includes("/hosted-link/")));
        assert.equal(settings?.open ?? false, false);
        assert.equal(infos.length, 1);
        assert.match(infos[0]!, /GitLab/);
      } finally {
        await unmount();
      }
    });
  } finally {
    globalThis.fetch = linkedFetch;
    toast.info = showInfo;
  }
});

void test("the Continue toast names only a picked host that has no linked account", () => {
  const issue = "submit.v2.repo.issue.repository";
  const status = { github: { connected: true, status: "ok" }, gitlab: { connected: false, status: "ok" } };
  const accounts = {
    byProvider: (host: string) =>
      (status[host as keyof typeof status] ?? null) as ReturnType<
        Parameters<typeof unlinkedRepoHost>[2]["byProvider"]
      >,
    loading: false,
    error: false,
  };
  const draft = (next: Partial<RepoDraft>): RepoDraft => ({ ...repo, repository: "", ...next });
  assert.equal(unlinkedRepoHost(issue, draft({ provider: "gitlab" }), accounts), "gitlab");
  assert.equal(unlinkedRepoHost(issue, draft({ provider: "github" }), accounts), null);
  // No host picked yet: the toast asks for a repository, and names no host.
  assert.equal(unlinkedRepoHost(issue, draft({ provider: undefined }), accounts), null);
  assert.equal(unlinkedRepoHost(issue, { ...draft({}), provider: undefined, localPath: "" }, accounts), null);
  assert.equal(unlinkedRepoHost("submit.v2.repo.issue.branch", draft({ provider: "gitlab" }), accounts), null);
  assert.equal(unlinkedRepoHost(null, draft({ provider: "gitlab" }), accounts), null);
  for (const state of [{ loading: true }, { error: true }])
    assert.equal(unlinkedRepoHost(issue, draft({ provider: "gitlab" }), { ...accounts, ...state }), null);
});

void test("in the Mac app the Continue toast does not ask to connect GitHub (SKY-1258)", () => {
  const issue = "submit.v2.repo.issue.repository";
  const accounts = { byProvider: () => null, loading: false, error: false };
  const draft = (provider: RepoDraft["provider"]): RepoDraft => ({ ...repo, repository: "", provider });
  // The Mac's own git lists GitHub, so the toast asks for a repository instead.
  assert.equal(unlinkedRepoHost(issue, draft("github"), accounts, true), null);
  // The Mac's git covers only GitHub: another host still needs its link.
  assert.equal(unlinkedRepoHost(issue, draft("gitlab"), accounts, true), "gitlab");
  assert.equal(unlinkedRepoHost(issue, draft("github"), accounts, false), "github");
});

void test("a host pick under Create new goes into the draft", async () => {
  const empty: RepoDraft = { ...repo, provider: undefined, repository: "" };
  const sent: RepoDraft[] = [];
  const { container, unmount } = await mount(empty, (next) => sent.push(next));
  try {
    await React.act(async () => sourceCards(container)[1]!.click());
    const hosts = [...container.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
    await React.act(async () => hosts[1]!.click());
    assert.equal(sent.at(-1)?.provider, "gitlab");
    assert.equal(sent.at(-1)?.repository, "");
  } finally {
    await unmount();
  }
});

void test("under Create new, a look at another host keeps a picked repository", async () => {
  const picked: RepoDraft = { ...repo, provider: undefined, repository: "acme/app" };
  const sent: RepoDraft[] = [];
  const { container, unmount } = await mount(picked, (next) => sent.push(next));
  try {
    await React.act(async () => sourceCards(container)[1]!.click());
    const hosts = [...container.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
    await React.act(async () => hosts[0]!.click());
    await React.act(async () => hosts[1]!.click());
    assert.equal(sent.some((next) => next.repository !== "acme/app"), false);
  } finally {
    await unmount();
  }
});

void test("Create new and the folder cards forget a host with no picked repository and keep a git draft", async () => {
  const bridge: Bridge = { pickFolder: async () => null, createFolder: async () => null };
  await asDesktop(bridge, true, async () => {
    for (const card of [1, 2, 3]) {
      const sent: RepoDraft[] = [];
      const { container, unmount } = await mountControlled(
        { ...repo, provider: "github", repository: "" },
        sent,
      );
      try {
        await React.act(async () => sourceCards(container)[card]!.click());
        assert.equal(sent.length, 1, `card ${card}`);
        assert.equal("localPath" in sent[0]!, false, `card ${card}`);
        assert.equal("provider" in sent[0]!, false, `card ${card}`);
      } finally {
        await unmount();
      }
    }
  });
});

void test("the new folder card keeps the picked folder in view", async () => {
  const bridge: Bridge = { pickFolder: async () => null, createFolder: async () => null };
  await asDesktop(bridge, true, async () => {
    const sent: RepoDraft[] = [];
    const { container, unmount } = await mountControlled(
      { ...repo, provider: undefined, repository: "", localPath: "/Users/me/app" },
      sent,
    );
    try {
      await React.act(async () => sourceCards(container)[3]!.click());
      assert.equal(sourceCards(container)[3]!.getAttribute("aria-pressed"), "true");
      assert.ok(container.querySelector("#v2-repo-folder-path")?.textContent?.includes("/Users/me/app"));
      assert.ok(container.querySelector("#v2-repo-folder-name"), "no new folder field");
      assert.deepEqual(sent, []);
    } finally {
      await unmount();
    }
  });
});

// SKY-1239: the Mac holds no GitHub token, so a GitHub pick under "existing"
// never starts a sign-in. With no working git login the picker shows the
// `gh auth login` advice and still takes a pasted repository URL.
void test("a Mac GitHub pick with no git login shows the gh advice and takes a pasted URL", async () => {
  const plain = globalThis.fetch;
  const calls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    if (url.endsWith("/connectors"))
      return new Response(JSON.stringify({ connectors: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    if (url.includes("/local/git-access/repos"))
      return new Response(JSON.stringify({ detail: "gh is not signed in." }), {
        status: 502,
        headers: { "Content-Type": "application/json" },
      });
    return new Response("{}", { status: 500 });
  }) as typeof fetch;
  const sent: RepoDraft[] = [];
  try {
    await asDesktop(undefined, true, async () => {
      const { container, unmount } = await mount({ ...repo, provider: undefined, repository: "" }, (next) =>
        sent.push(next),
      );
      try {
        await React.act(async () => sourceCards(container)[0]!.click());
        const hosts = [...container.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
        await React.act(async () => hosts[0]!.click());
        await React.act(async () => {});
        assert.ok(!calls.some((url) => url.includes("/oauth/start") || url.includes("/hosted-link/")));
        assert.equal(settings?.open ?? false, false);
        assert.ok(container.querySelector("#bb-repo-name"), "no repository picker");
        assert.ok((container.textContent ?? "").includes("gh auth login"), "no gh advice");
        const field = container.querySelector<HTMLInputElement>('input[type="search"], input');
        assert.ok(field, "no search field");
        await React.act(async () => {
          const set = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
          set.call(field, "https://github.com/octo/app.git");
          field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
        });
        const row = buttonWithText(container, "octo/app");
        assert.ok(row, "no row for the pasted URL");
        await React.act(async () => row.click());
        assert.equal(sent.at(-1)?.repository, "octo/app");
      } finally {
        await unmount();
      }
    });
  } finally {
    globalThis.fetch = plain;
  }
});

// SKY-1258: the Mac app lists GitHub with the Mac's own git, so the pickers
// show with no GitHub connector link.
void test("the Mac app shows the GitHub pickers with no connector link", async () => {
  const plain = globalThis.fetch;
  const calls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    const json = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    if (url.endsWith("/connectors")) return json({ connectors: [] });
    if (url.includes("/local/git-access/branches"))
      return json({ default_branch: "main", branches: ["main", "dev"] });
    if (url.includes("/local/git-access/repos")) return json({ repositories: [] });
    return new Response("{}", { status: 500 });
  }) as typeof fetch;
  try {
    // The hosted web keeps the connector gate: no picker, and no local route call.
    {
      const { container, unmount } = await mount(repo);
      try {
        assert.equal(container.querySelector("#v2-repo-branch"), null);
        assert.ok(!calls.some((url) => url.includes("/local/")));
      } finally {
        await unmount();
      }
    }
    await asDesktop(undefined, true, async () => {
      const { container, unmount } = await mount(repo);
      try {
        await React.act(async () => {});
        assert.ok(container.querySelector("#v2-repo-branch"), "no branch picker");
        assert.ok(calls.some((url) => url.includes("/local/git-access/branches")));
      } finally {
        await unmount();
      }
      // A GitHub pick under "existing" starts no sign-in.
      const empty: RepoDraft = { ...repo, provider: undefined, repository: "" };
      const sent: RepoDraft[] = [];
      const picked = await mount(empty, (next) => sent.push(next));
      try {
        await React.act(async () => {});
        const cards = [...picked.container.querySelectorAll<HTMLButtonElement>("button[aria-pressed]")];
        await React.act(async () => cards[0]!.click());
        const hosts = [...picked.container.querySelectorAll<HTMLButtonElement>('[role="radio"]')];
        await React.act(async () => hosts[0]!.click());
        assert.ok(!calls.some((url) => url.includes("/oauth/start") || url.includes("/relay")));
        assert.equal(settings?.open ?? false, false);
        assert.equal(sent.at(-1)?.provider, "github");
        assert.ok(picked.container.querySelector("#bb-repo-name"), "no repository picker");
        // Create new still needs the GitHub connector.
        await React.act(async () => cards[1]!.click());
        await React.act(async () => {
          picked.container.querySelectorAll<HTMLButtonElement>('[role="radio"]')[0]!.click();
        });
        assert.equal(picked.container.querySelector("#v2-repo-new-name"), null);
      } finally {
        await picked.unmount();
      }
    });
  } finally {
    globalThis.fetch = plain;
  }
});

void test("the branch is a busy picker while its list loads, and a typed field after a failure", async () => {
  const plain = globalThis.fetch;
  let fail = () => {};
  globalThis.fetch = ((input: RequestInfo | URL) =>
    String(input).includes("/branches")
      ? new Promise<Response>((resolve) => {
          fail = () => resolve(new Response("{}", { status: 500 }));
        })
      : plain(input)) as typeof fetch;
  const { container, unmount } = await mount(repo);
  try {
    const busy = container.querySelector("#v2-repo-branch");
    assert.equal(busy?.tagName, "BUTTON");
    assert.equal(busy?.getAttribute("aria-busy"), "true");
    await React.act(async () => {
      fail();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.equal(container.querySelector("#v2-repo-branch")?.tagName, "INPUT");
  } finally {
    globalThis.fetch = plain;
    await unmount();
  }
});

void test("the commit list shows its wait outside the status, and only a good read teaches its time", async () => {
  const plain = globalThis.fetch;
  let answer = (_status: number) => {};
  globalThis.fetch = ((input: RequestInfo | URL) =>
    String(input).includes("/commits?")
      ? new Promise<Response>((resolve) => {
          answer = (status) =>
            resolve(
              new Response(JSON.stringify({ commits: [] }), {
                status,
                headers: { "Content-Type": "application/json" },
              }),
            );
        })
      : plain(input)) as typeof fetch;
  let now = 0;
  const clock = mock.method(performance, "now", () => now);
  const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  try {
    for (const [status, learned] of [
      [500, null],
      [200, 6000],
    ] as const) {
      const { container, unmount } = await mount(repo);
      try {
        await React.act(async () =>
          container.querySelector<HTMLButtonElement>("#v2-repo-commit")!.click(),
        );
        now += 6000;
        // A tick of the wait shows its line.
        await React.act(async () => new Promise((resolve) => setTimeout(resolve, 700)));
        const list = document.querySelector("#v2-repo-commit-list")!;
        const line = list.parentElement!.querySelector('[role="progressbar"]');
        assert.ok(line, "the list shows no wait line");
        assert.equal(line.closest('[role="status"]'), null);
        await React.act(async () => {
          answer(status);
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
        assert.equal(expectedWait("submit:v2-repo-commit"), learned, `status ${status}`);
      } finally {
        await unmount();
      }
    }
  } finally {
    clock.mock.restore();
    globalThis.fetch = plain;
  }
});

void test("the accounts wait shows its line outside the status, and only a good read teaches its time", async () => {
  const plain = globalThis.fetch;
  let answer = (_status: number) => {};
  globalThis.fetch = (() =>
    new Promise<Response>((resolve) => {
      answer = (status) =>
        resolve(
          new Response(JSON.stringify({ connectors: [] }), {
            status,
            headers: { "Content-Type": "application/json" },
          }),
        );
    })) as typeof fetch;
  let now = 0;
  const clock = mock.method(performance, "now", () => now);
  const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
  try {
    for (const [status, learned] of [
      [500, null],
      [200, 6000],
    ] as const) {
      const { container, unmount } = await mount({ ...repo, repository: "" });
      try {
        now += 6000;
        // A tick of the wait shows its line.
        await React.act(async () => new Promise((resolve) => setTimeout(resolve, 700)));
        const line = container.querySelector('[role="progressbar"]');
        assert.ok(line, "the card shows no wait line");
        assert.equal(line.closest('[role="status"]'), null);
        await React.act(async () => {
          answer(status);
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
        assert.equal(container.querySelector('[role="progressbar"]'), null);
        assert.equal(expectedWait("submit-accounts"), learned, `status ${status}`);
      } finally {
        await unmount();
      }
    }
  } finally {
    clock.mock.restore();
    globalThis.fetch = plain;
  }
});
