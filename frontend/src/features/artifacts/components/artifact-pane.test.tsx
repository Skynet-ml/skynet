/*
 * node --test cannot load .tsx, so this runs through jiti (artifact-pane.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { after, it, mock } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { show } from "@/shared/ui/agent/__fixtures__/written";
import { act } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import type { PaneTabs, TabProps } from "../tabs/registry";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
});
// The classic JSX transform the test loader applies reads a global React.
Object.assign(globalThis, {
  // The subagent model chip loads provider logos, which read these at import.
  customElements: dom.window.customElements,
  matchMedia: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent: () => true,
  }),
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  CustomEvent: dom.window.CustomEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  // Radix Dialog reads these on mount.
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  NodeFilter: dom.window.NodeFilter,
  HTMLInputElement: dom.window.HTMLInputElement,
  Node: dom.window.Node,
  Element: dom.window.Element,
  // jsdom has no ResizeObserver; a stub that never fires is enough here.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
  cancelAnimationFrame: (id: ReturnType<typeof setTimeout>) => clearTimeout(id),
  // By default the pane's artifact read never answers, so the tab stays in its loading state.
  fetch: (url: string) => respond(String(url)),
});
// By default no read answers.
const RESPOND = (_url: string) => new Promise<Response>(() => {});
let respond: (url: string) => Promise<Response> = RESPOND;
after(() => dom.window.close());
const { createRoot } = await import("react-dom/client");
const {
  CHANGES_TAB,
  EMPTY_PANE,
  endArtifactDraft,
  openArtifact,
  paneReducer,
  publishArtifactDraft,
} = await import("../hooks/use-artifacts");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { apiUrl } = await import("@/shared/lib/api");
const { PaneHost } = await import("./PaneHost");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { DetachedFiles } = await import("@/shared/lib/file-tabs");
const CHANGES_TEXT = "changes-pane";
// The Changes tab and each opened tab's select button. Tasks and Library are fixed
// tabs after Changes; a close button and a preview's select button carry an aria-label.
const TAB = '[role="group"] > button:first-child, [role="group"] > div > button:not([aria-label])';
const { ArtifactCard, replacedArtifactCalls } = await import(
  "../../agent-panel/components/ArtifactCard"
);
const { AppFrame, ArtifactFrame } = await import("./ArtifactFrame");
const { FRAME_ERROR, FRAME_LEFT, FRAME_READY } = await import("../lib/frame-document");
const { ARTIFACT_QUESTION_CLOSE_EVENT, ARTIFACT_QUESTION_EVENT, BRIDGE_REQUEST } = await import(
  "../lib/bridge-protocol"
);
const { ArtifactCode, ArtifactPreview } = await import("./renderers");
const { ArtifactHeader } = await import("./ArtifactHeader");

void it("an open adds a tab and selects it; a second open of it keeps one tab", () => {
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1", title: "Plan", kind: "markdown" });
  assert.deepEqual(
    state.tabs.map((t) => t.key),
    ["a1"],
  );
  assert.equal(state.selected, "a1");
  state = paneReducer(state, { type: "select", key: CHANGES_TAB });
  state = paneReducer(state, { type: "open", id: "a1", version: 2 });
  assert.equal(state.tabs.length, 1);
  assert.equal(state.tabs[0]?.version, 2);
  assert.equal(state.tabs[0]?.title, "Plan");
  assert.equal(state.selected, "a1");
});

void it("a draft opens a tab that the finished call's open takes over in place", () => {
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1" });
  state = paneReducer(state, {
    type: "draft",
    draft: { callId: "c1", artifactId: null, title: "New", kind: "html", content: "<p>" },
  });
  assert.deepEqual(
    state.tabs.map((t) => t.key),
    ["a1", "draft:c1"],
  );
  assert.equal(state.selected, "draft:c1");
  state = paneReducer(state, { type: "select", key: "a1" });
  // A later chunk of the same draft does not take the user back.
  state = paneReducer(state, {
    type: "draft",
    draft: { callId: "c1", artifactId: null, title: "New", kind: "html", content: "<p>Hi" },
  });
  assert.equal(state.selected, "a1");
  state = paneReducer(state, { type: "open", id: "a2", callId: "c1" });
  assert.deepEqual(
    state.tabs.map((t) => t.key),
    ["a1", "a2"],
  );
  assert.equal(state.tabs[1]?.draft, null);
  assert.equal(state.tabs[1]?.title, "New");
});

void it("closing the selected tab selects its neighbor, then Changes", () => {
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1" });
  state = paneReducer(state, { type: "open", id: "a2" });
  state = paneReducer(state, { type: "close", key: "a2" });
  assert.equal(state.selected, "a1");
  state = paneReducer(state, { type: "close", key: "a1" });
  assert.deepEqual(state, EMPTY_PANE);
  assert.equal(paneReducer(state, { type: "select", key: "gone" }), state);
});

void it("with no tab open the host shows one Overview tab with the choices", () => {
  const html = renderToStaticMarkup(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  // Changes is a tab like the others, so it mounts only when it opens.
  assert.doesNotMatch(html, /changes-pane/);
  // The seven choices, the Overview tab with its close button, and the + button.
  assert.match(html, /data-new-tab/);
  assert.equal(html.match(/<button/g)?.length, 10);
  assert.equal(html.match(/aria-current/g)?.length, 1);
  assert.equal(html.match(/data-chip="overview"/g)?.length, 1);
});

void it("an open event adds a selected tab and shows the pane; the last close hides the pane", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  let opened = 0;
  let emptied = 0;
  await act(async () => {
    root.render(
      <TooltipProvider>
        <PaneHost
          changes={<p>{CHANGES_TEXT}</p>}
          onOpen={() => opened++}
          onEmpty={() => emptied++}
        />
      </TooltipProvider>,
    );
  });
  await act(async () => {
    openArtifact({ id: "a1", title: "Plan", kind: "markdown" });
  });
  assert.equal(opened, 1);
  const tabs = [...host.querySelectorAll(TAB)];
  assert.deepEqual(
    tabs.map((t) => t.getAttribute("aria-current")),
    ["true"],
  );
  assert.match(tabs[0]?.textContent ?? "", /Plan/);

  const close = host.querySelector<HTMLButtonElement>('[role="group"] button[aria-label]');
  assert.ok(close);
  await act(async () => close.click());
  // Only the Overview stays in the row, and the host asks to hide the pane.
  assert.equal(host.querySelectorAll(OPEN_CHIP).length, 0);
  assert.equal(emptied, 1);
  await act(async () => root.unmount());
  host.remove();
});

void it("a pull request tab in front follows the chat; another tab in front stays", async () => {
  const env = (window as unknown as { __APP_ENV__?: object }).__APP_ENV__;
  Object.assign(window, { __APP_ENV__: { ...env, localMode: true } });
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  const one = "https://github.com/o/r/pull/1";
  const two = "https://github.com/o/r/pull/2";
  const follow = async (ref: string, follows: string) => {
    let taken: boolean | undefined;
    await act(async () => {
      taken = openPaneTab({ kind: "pull-request", ref, preview: false, follows });
    });
    return taken;
  };
  assert.equal(await follow(two, one), false, "no pull request tab is open");
  await act(async () => void openPaneTab({ kind: "pull-request", ref: `${one}#issuecomment-5`, preview: false }));
  assert.equal(await follow(one, two), false, "the tab shows another pull request");
  assert.equal(await follow(two, one), true);
  assert.equal(await follow(one, two), true, "the tab showed the next pull request");
  await act(async () => void openPaneTab({ kind: "changes", ref: null, preview: false }));
  assert.equal(await follow(two, one), false, "the user looks at another tab");
  assert.match(view.host.textContent ?? "", /changes-pane/);
  await view.unmount();
  Object.assign(window, { __APP_ENV__: env });
});

void it("a tab close keeps focus: on the selected tab, then on the Overview tab", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => {
    openPaneTab({ kind: "changes", ref: null, preview: false });
  });
  assert.match(view.host.textContent ?? "", /changes-pane/);
  await act(async () => {
    openArtifact({ id: "a1", title: "One", kind: "markdown" });
    openArtifact({ id: "a2", title: "Two", kind: "markdown" });
  });
  const closeButton = () => {
    const close = view.host.querySelector<HTMLButtonElement>('[role="group"] button[aria-label]');
    assert.ok(close);
    close.focus();
    return close;
  };
  // Changes closes like any tab, and its pane unmounts with it.
  let close = closeButton();
  await act(async () => close.click());
  assert.doesNotMatch(view.host.textContent ?? "", /changes-pane/);
  close = closeButton();
  await act(async () => close.click());
  const tabs = [...view.host.querySelectorAll<HTMLElement>(TAB)];
  assert.deepEqual(
    tabs.map((t) => t.textContent),
    ["Two"],
  );
  assert.equal(document.activeElement, tabs[0]);
  assert.equal(document.activeElement?.getAttribute("aria-current"), "true");

  close = closeButton();
  await act(async () => close.click());
  assert.equal(view.host.querySelectorAll(OPEN_CHIP).length, 0);
  // With no tab left, the Overview tab keeps the focus in the pane.
  assert.ok(document.activeElement === view.host.querySelector('[data-chip="overview"] button'));
  await view.unmount();
});

const plusButton = (host: HTMLElement) =>
  host.querySelector<HTMLButtonElement>(
    `button[aria-label="${msg("artifacts.new_tab")}"]:not([role="group"] *)`,
  )!;
const clickPlus = (host: HTMLElement) => act(async () => plusButton(host).click());
const clickTile = (host: HTMLElement, label: string) =>
  act(async () =>
    [...host.querySelectorAll<HTMLButtonElement>("[data-new-tab] button")]
      .find((b) => b.textContent === label)!
      .click(),
  );
const chipIds = (host: HTMLElement) =>
  [...host.querySelectorAll<HTMLElement>("[data-chip]")].map((c) => c.dataset.chip);
const currentChip = (host: HTMLElement) =>
  host.querySelector('[aria-current="true"]')?.closest<HTMLElement>("[data-chip]")?.dataset.chip;
const clickChip = (host: HTMLElement, id: string, which: "select" | "close" = "select") =>
  act(async () =>
    [...host.querySelectorAll<HTMLButtonElement>(`[data-chip="${id}"] button`)]
      .at(which === "select" ? 0 : -1)!
      .click(),
  );

void it("an opened tab scrolls its whole chip into view until the chip stops growing", async () => {
  const proto = HTMLElement.prototype;
  const { scrollIntoView, getAnimations } = proto;
  const scrolled: Array<string | undefined> = [];
  const grow = { playState: "running" };
  try {
    // Chromium returns a promise here; an effect that returned it would fail as its cleanup.
    proto.scrollIntoView = function (this: HTMLElement) {
      scrolled.push(this.dataset.chip);
      return Promise.resolve();
    } as typeof scrollIntoView;
    proto.getAnimations = () => [grow as Animation];
    const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
    await act(async () => openPaneTab({ kind: "subagents", ref: null, preview: false }));
    scrolled.length = 0;
    await clickPlus(view.host);
    const frames = () => act(async () => void (await new Promise((r) => setTimeout(r, 30))));
    await frames();
    assert.ok(scrolled.length > 2, "it scrolls again while the chip grows");
    assert.deepEqual([...new Set(scrolled)], ["overview"], "the chip, with its close button");
    grow.playState = "finished";
    await frames();
    const count = scrolled.length;
    await frames();
    assert.equal(scrolled.length, count, "no more scrolls after the growth");
    await view.unmount();
  } finally {
    Object.assign(proto, { scrollIntoView, getAnimations });
  }
});

void it("the + button opens an Overview tab; a pick there takes its place in the row", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => openPaneTab({ kind: "subagents", ref: null, preview: false }));
  assert.deepEqual(chipIds(view.host), ["subagents"], "the empty pane's Overview left");
  await clickPlus(view.host);
  assert.deepEqual(chipIds(view.host), ["subagents", "overview"]);
  assert.equal(currentChip(view.host), "overview");
  assert.equal(
    view.host.querySelector('[data-chip="overview"]')?.textContent,
    msg("artifacts.overview.tab"),
  );
  // A tab that opens after the Overview shows that each pick keeps the Overview's place.
  await act(async () => openPaneTab({ kind: "setup", ref: null, preview: false }));
  assert.deepEqual(chipIds(view.host), ["subagents", "overview", "setup"]);
  await clickChip(view.host, "overview");
  await clickTile(view.host, msg("artifacts.jobs_tab.label"));
  assert.deepEqual(chipIds(view.host), ["subagents", "tasks", "setup"]);
  assert.equal(currentChip(view.host), "tasks");
  assert.ok(!view.host.querySelector("[data-new-tab]"));
  // One more tab of a kind that is open takes the place too.
  await clickPlus(view.host);
  await act(async () => openArtifact({ id: "a1", title: "One", kind: "markdown" }));
  await clickChip(view.host, "overview");
  await clickTile(view.host, msg("agent.background.tab"));
  assert.deepEqual(chipIds(view.host).slice(0, 4), ["subagents", "tasks", "setup", "subagents#2"]);
  assert.equal(chipIds(view.host).length, 5);
  assert.equal(currentChip(view.host), "subagents#2");
  await view.unmount();
});

void it("each + click does something: it selects the open Overview, or adds one more", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  // The empty pane's own Overview is in front, so a click adds a second one.
  await clickPlus(view.host);
  assert.deepEqual(chipIds(view.host), ["overview", "overview#2"]);
  assert.equal(currentChip(view.host), "overview#2");
  // Both are open tabs, so a click on the first one selects it.
  await clickChip(view.host, "overview");
  assert.equal(currentChip(view.host), "overview");
  await clickChip(view.host, "overview#2");
  assert.equal(currentChip(view.host), "overview#2");
  await clickTile(view.host, msg("artifacts.jobs_tab.label"));
  assert.deepEqual(chipIds(view.host), ["overview", "tasks"]);
  await clickPlus(view.host);
  assert.deepEqual(chipIds(view.host), ["overview", "tasks"], "the open Overview comes to front");
  assert.equal(currentChip(view.host), "overview");
  await view.unmount();
});

void it("an Overview tab closes like the others, and the last close closes the pane", async () => {
  let emptied = 0;
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} onEmpty={() => emptied++} />);
  await clickPlus(view.host);
  await clickChip(view.host, "overview#2", "close");
  assert.deepEqual(chipIds(view.host), ["overview"]);
  assert.equal(emptied, 0);
  await clickChip(view.host, "overview", "close");
  assert.equal(emptied, 1);
  // The hidden pane is ready with a new Overview for the next open, which also closes.
  assert.deepEqual(chipIds(view.host), ["overview"]);
  await clickChip(view.host, "overview", "close");
  assert.equal(emptied, 2);
  await view.unmount();
});

void it("an Overview tab saves and restores; an empty pane's own one does not save", async () => {
  const saves: Array<{ tabs: unknown[]; active: string | null }> = [];
  const pane = (saved: PaneTabs) => (
    <PaneHost
      changes={<p>{CHANGES_TEXT}</p>}
      chatKey="A"
      conversationId="A"
      saved={saved}
      onTabsChange={(tabs) => saves.push(tabs)}
    />
  );
  const first = await mount(pane(parsePaneTabs(null)));
  assert.deepEqual(chipIds(first.host), ["overview"]);
  assert.deepEqual(saves, []);
  await clickTile(first.host, msg("artifacts.jobs_tab.label"));
  await clickPlus(first.host);
  await first.unmount();
  const again = await mount(pane(parsePaneTabs(JSON.parse(JSON.stringify(saves.at(-1))))));
  assert.deepEqual(chipIds(again.host), ["tasks", "overview"]);
  assert.equal(currentChip(again.host), "overview");
  await again.unmount();
});

void it("each pick opens one more tab, also for Setup", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  const pick = async (label: string) => {
    const tile = [...view.host.querySelectorAll<HTMLButtonElement>("[data-new-tab] button")].find(
      (b) => b.textContent === label,
    );
    assert.ok(tile, label);
    await act(async () => tile.click());
  };
  const plus = () =>
    view.host.querySelector<HTMLButtonElement>(
      `button[aria-label="${msg("artifacts.new_tab")}"]:not([role="group"] *)`,
    );
  const chips = () =>
    [...view.host.querySelectorAll('[role="group"] > div')].map((d) => d.textContent);
  const current = () => view.host.querySelector('[role="group"] [aria-current="true"]');
  await pick(msg("artifacts.jobs_tab.label"));
  await act(async () => plus()?.click());
  await pick(msg("artifacts.jobs_tab.label"));
  const tasks = msg("artifacts.jobs_tab.label");
  assert.deepEqual(chips(), [tasks, tasks]);
  // The new tab is the selected one, and each tab keeps its own body.
  const chipButton = (i: number) =>
    view.host.querySelector('[role="group"]')?.children.item(i)?.querySelector("button") ?? null;
  assert.equal(current(), chipButton(1));
  await act(async () => plus()?.click());
  await pick(msg("artifacts.setup_tab"));
  await act(async () => plus()?.click());
  await pick(msg("artifacts.setup_tab"));
  const setup = msg("artifacts.setup_tab");
  assert.deepEqual(chips(), [tasks, tasks, setup, setup]);
  assert.equal(current(), chipButton(3));
  // The first Tasks tab still selects, and the second tab stays.
  await act(async () => chipButton(0)?.click());
  assert.equal(current(), chipButton(0));
  assert.equal(chips().length, 4);
  await view.unmount();
});

void it("a second Files pick opens a second Files tab with its own Changes pane", async () => {
  // Each mounted Changes pane counts itself and reads whether it is an extra tab.
  const panes: boolean[] = [];
  function Changes() {
    const detached = React.useContext(DetachedFiles);
    const [n] = React.useState(() => panes.push(detached));
    return <p data-pane={n}>{CHANGES_TEXT}</p>;
  }
  const view = await mount(<PaneHost changes={<Changes />} />);
  const pick = async () => {
    const tile = [...view.host.querySelectorAll<HTMLButtonElement>("[data-new-tab] button")].find(
      (b) => b.textContent === msg("artifacts.files_tab"),
    );
    assert.ok(tile);
    await act(async () => tile.click());
  };
  await pick();
  await act(async () =>
    view.host
      .querySelector<HTMLButtonElement>(
        `button[aria-label="${msg("artifacts.new_tab")}"]:not([role="group"] *)`,
      )
      ?.click(),
  );
  await pick();
  const files = msg("artifacts.files_tab");
  const chips = [...view.host.querySelectorAll('[role="group"] > div')].map((d) => d.textContent);
  assert.deepEqual(chips, [files, files]);
  // Two panes render: the first follows the pane's file tabs, the second keeps its own view.
  assert.deepEqual(panes, [false, true]);
  assert.equal(view.host.querySelectorAll("[data-pane]").length, 2);
  await view.unmount();
});

void it("the Files tile opens the file explorer tab, not the picker", async () => {
  let pickerOpen = false;
  const view = await mount(
    <PaneHost
      changes={<p>{CHANGES_TEXT}</p>}
      renderPicker={({ open }) => {
        pickerOpen = open;
        return null;
      }}
    />,
  );
  const files = [...view.host.querySelectorAll<HTMLButtonElement>("[data-new-tab] button")].find(
    (b) => b.textContent?.includes(msg("artifacts.files_tab")),
  );
  assert.ok(files);
  await act(async () => files.click());
  assert.equal(pickerOpen, false);
  assert.ok(view.host.textContent?.includes(CHANGES_TEXT));
  await view.unmount();
});

void it("offers no Files tile without a connected repository or local folder", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} hasFiles={false} />);
  const tiles = [...view.host.querySelectorAll("[data-new-tab] button")].map((b) => b.textContent);
  assert.ok(tiles.length > 0);
  assert.ok(!tiles.includes(msg("artifacts.files_tab")));
  await view.unmount();
});

void it("each new open of the pane shows an Overview tab first, and the open tabs stay", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} overviewAsk={0} />);
  await act(async () => {
    openArtifact({ id: "a1", title: "One", kind: "markdown" });
  });
  assert.equal(view.host.querySelector("[data-new-tab]"), null);
  // The toggle opens the pane again: an Overview tab shows, and One stays in the row.
  await view.render(<PaneHost changes={<p>{CHANGES_TEXT}</p>} overviewAsk={1} />);
  assert.ok(view.host.querySelector("[data-new-tab]"));
  assert.deepEqual(artifactTabs(view.host), ["One"]);
  assert.equal(currentChip(view.host), "overview");
  // A pick of One shows it; a render with the same ask keeps it on screen.
  await act(async () => view.host.querySelector<HTMLButtonElement>(TAB)!.click());
  assert.equal(view.host.querySelector("[data-new-tab]"), null);
  await view.render(<PaneHost changes={<p>{CHANGES_TEXT}</p>} overviewAsk={1} />);
  assert.equal(view.host.querySelector("[data-new-tab]"), null);
  assert.equal(view.host.querySelector('[role="group"] [aria-current="true"]')?.textContent, "One");
  assert.equal(view.host.querySelector("[data-workspace]"), null, "the page has no workspace row");
  await view.unmount();
});

const flush = () => act(async () => new Promise<void>((r) => setTimeout(r, 0)));

// The frame hashes its content on another thread, so one flush can end before the build starts.
const settle = async (done: (host: HTMLElement) => boolean, host: HTMLElement) => {
  for (let i = 0; i < 500 && !done(host); i++) await flush();
};
const building = (host: HTMLElement) =>
  !!host.textContent?.includes(msg("artifacts.runtime.building"));

async function mount(node: React.ReactNode) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => root.render(<TooltipProvider>{node}</TooltipProvider>));
  return {
    host,
    render: (next: React.ReactNode) =>
      act(async () => root.render(<TooltipProvider>{next}</TooltipProvider>)),
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

const call = (over: Record<string, unknown>) =>
  ({
    id: "c1",
    tool: "create_artifact",
    status: "running",
    startedAt: 0,
    endedAt: null,
    ...over,
  }) as never;

// A chip of an open tab other than an Overview.
const OPEN_CHIP = '[data-chip]:not([data-chip^="overview"])';
const artifactTabs = (host: HTMLElement) =>
  [...host.querySelectorAll(TAB)]
    .map((t) => t.textContent)
    .filter((name) => name !== msg("artifacts.overview.tab"));

void it("the Overview page's Subagents row shows a status while a subagent works", async () => {
  const { publishSubagents } = await import("../tabs/subagents-tab");
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  const status = () => view.host.querySelector('[data-status="subagents"]');
  const publish = (over: Record<string, unknown>) =>
    act(async () =>
      publishSubagents({
        items: [{ call: call({ tool: "spawn_subagent", payload: {}, ...over }), children: [] }],
        formatElapsed: () => "",
        canStop: () => false,
        stop() {},
        stopAll() {},
      } as never),
    );
  assert.equal(status(), null);
  await publish({ status: "running" });
  assert.ok(status()?.textContent?.includes(formatMsg("agent.background.running_count", { count: 1 })));
  // An idle subagent needs no note on the row.
  await publish({ status: "done", endedAt: 1 });
  assert.equal(status(), null);
  await act(async () => publishSubagents(null));
  await view.unmount();
});

void it("a failed call ends its draft: a new artifact shows the failure, a rewrite reverts", () => {
  const draft = (artifactId: string | null) =>
    ({
      type: "draft",
      draft: { callId: "c1", artifactId, title: "T", kind: "html", content: "<p>" },
    }) as const;
  let state = paneReducer(EMPTY_PANE, draft(null));
  state = paneReducer(state, { type: "draft_end", callId: "c1", artifactId: null, failed: true });
  assert.equal(state.tabs[0]?.writing, false);
  assert.equal(state.tabs[0]?.failed, true);
  assert.equal(state.tabs[0]?.draft, null);

  state = paneReducer(EMPTY_PANE, { type: "open", id: "a1" });
  const reload = state.tabs[0]?.reload ?? 0;
  state = paneReducer(state, draft("a1"));
  assert.equal(state.tabs[0]?.draft, "<p>");
  state = paneReducer(state, { type: "draft_end", callId: "c1", artifactId: "a1", failed: true });
  assert.equal(state.tabs[0]?.writing, false);
  assert.equal(state.tabs[0]?.draft, null, "copy and download take the saved text again");
  assert.equal(state.tabs[0]?.failed, false);
  assert.equal(state.tabs[0]?.reload, reload + 1);

  // A placeholder row that goes takes its tab with it.
  state = paneReducer(EMPTY_PANE, draft(null));
  state = paneReducer(state, { type: "draft_end", callId: "c1", artifactId: null, failed: false });
  assert.deepEqual(state, EMPTY_PANE);
});

void it("an older call's end or save leaves a newer call's draft of the same artifact alone", () => {
  const draft = (callId: string, content: string) =>
    ({
      type: "draft",
      draft: { callId, artifactId: "a1", title: "T", kind: "html", content },
    }) as const;
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1" });
  state = paneReducer(state, draft("c1", "<p>old"));
  state = paneReducer(state, draft("c2", "<p>new"));
  state = paneReducer(state, { type: "draft_end", callId: "c1", artifactId: "a1", failed: true });
  assert.equal(state.tabs[0]?.writing, true);
  assert.equal(state.tabs[0]?.draft, "<p>new");
  state = paneReducer(state, { type: "open", id: "a1", callId: "c1" });
  assert.equal(state.tabs[0]?.writing, true);
  assert.equal(state.tabs[0]?.draft, "<p>new");
  state = paneReducer(state, { type: "draft_end", callId: "c2", artifactId: "a1", failed: true });
  assert.equal(state.tabs[0]?.writing, false);
  assert.equal(state.tabs[0]?.draft, null);
});

void it("a call that starts on a closed artifact takes its placeholder's tab away", () => {
  const draft = (callId: string, artifactId: string | null, replaces?: string) =>
    ({
      type: "draft",
      draft: { callId, artifactId, replaces, title: "T", kind: "html", content: callId },
    }) as const;
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "X" });
  state = paneReducer(state, draft("c1", "X"));
  state = paneReducer(state, draft("pending:1", null));
  state = paneReducer(state, { type: "close", key: "X" });
  state = paneReducer(state, draft("c2", "X", "pending:1"));
  assert.deepEqual(state.tabs, [], "no placeholder stays Writing");
  assert.equal(state.selected, CHANGES_TAB);
  assert.deepEqual(
    state.closed.map((c) => c.callId),
    ["c1", "c2"],
  );
});

void it("a call whose placeholder the user closed stays closed, but other calls still write the open tab", () => {
  const draft = (callId: string, artifactId: string | null, replaces?: string) =>
    ({
      type: "draft",
      draft: { callId, artifactId, replaces, title: "T", kind: "html", content: callId },
    }) as const;
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1" });
  state = paneReducer(state, draft("pending:0", null));
  state = paneReducer(state, { type: "close", key: "draft:pending:0" });
  state = paneReducer(state, draft("B", "a1", "pending:0"));
  assert.deepEqual(
    state.closed.map((c) => c.callId),
    ["B"],
  );
  assert.equal(state.tabs[0]?.writing, false);
  state = paneReducer(state, draft("C", "a1"));
  assert.equal(state.tabs.length, 1);
  assert.equal(state.tabs[0]?.callId, "C");
  assert.equal(state.tabs[0]?.writing, true);
});

void it("a call's save lifts a closed call of the same artifact, also when the call wrote the tab", () => {
  const tab = {
    key: "X",
    slot: "X",
    id: "X",
    title: "",
    kind: null,
    version: null,
    failed: false,
    reload: 1,
    saved: 0,
  };
  const state = paneReducer(
    {
      tabs: [{ ...tab, writing: true, callId: "c1", draft: "one" }],
      selected: "X",
      closed: [{ callId: "c2", key: "X", draft: "two" }],
    },
    { type: "open", id: "X", callId: "c1" },
  );
  assert.equal(state.tabs[0]?.writing, true);
  assert.equal(state.tabs[0]?.callId, "c2");
  assert.equal(state.tabs[0]?.draft, "two");
  assert.deepEqual(state.closed, []);
});

void it("an older call's save under a newer writer marks the save, so a read from before it goes", () => {
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1" });
  state = paneReducer(state, {
    type: "draft",
    draft: { callId: "c2", artifactId: "a1", title: "T", kind: "html", content: null },
  });
  const before = state.tabs[0]?.reload ?? 0;
  state = paneReducer(state, { type: "open", id: "a1", callId: "c1" });
  assert.equal(state.tabs[0]?.reload, before + 1);
  assert.equal(state.tabs[0]?.saved, before + 1);
});

void it("a tool_pending row opens a Writing tab at once; its start takes it over; an error shows the failure", async () => {
  const card = (c: never) => (
    <>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} />
      <ArtifactCard call={c} />
    </>
  );
  const view = await mount(card(call({ id: "pending:0" })));
  assert.equal(artifactTabs(view.host).length, 1);
  assert.match(
    view.host.querySelector('[role="status"]')?.textContent ?? "",
    new RegExp(msg("artifacts.writing")),
  );

  await view.render(
    card(call({ payload: { arguments: { title: "Page", kind: "html", content: "<p>Hi" } } })),
  );
  assert.deepEqual(artifactTabs(view.host), ["Page"]);

  await view.render(
    card(
      call({
        status: "error",
        endedAt: 1,
        payload: { arguments: { title: "Page", kind: "html" } },
      }),
    ),
  );
  assert.deepEqual(artifactTabs(view.host), ["Page"]);
  assert.ok(view.host.textContent?.includes(msg("artifacts.card_failed")));
  assert.ok(!view.host.querySelector('[role="status"]'), "no tab stays Writing");
  await view.unmount();
});

void it("a placeholder's streamed text fills its Writing tab live, and its start's full text replaces it (SKY-1059)", async () => {
  const view = (c: never) => (
    <>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} />
      <ArtifactCard key={(c as { id: string }).id} call={c} />
    </>
  );
  const pending = (content: string) =>
    call({ id: "pending:0", payload: { arguments: { content } } });
  const page = await mount(view(pending("<p>Hel")));
  const code = [...page.host.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => b.getAttribute("aria-label") === msg("artifacts.code"),
  );
  await act(async () => code?.click());
  assert.ok(
    page.host.querySelector("pre")?.textContent?.includes("<p>Hel"),
    "the first chunk shows",
  );
  await page.render(view(pending("<p>Hello</p>")));
  assert.ok(
    page.host.querySelector("pre")?.textContent?.includes("<p>Hello</p>"),
    "the next chunk shows",
  );
  // A lost chunk left the stream short; the started call's full text wins.
  await page.render(
    view(
      call({
        id: "c-full",
        payload: { arguments: { title: "Page", kind: "html", content: "<p>Hello world</p>" } },
      }),
    ),
  );
  await flush();
  assert.deepEqual(artifactTabs(page.host), ["Page"]);
  assert.equal(page.host.querySelector("pre")?.textContent, "<p>Hello world</p>");
  await page.unmount();
});

void it("a placeholder whose row goes takes its streamed text away, so no Writing tab stays (SKY-1059)", async () => {
  const view = (c: never | null) => (
    <>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} />
      {c && <ArtifactCard key={(c as { id: string }).id} call={c} />}
    </>
  );
  const page = await mount(
    view(call({ id: "pending:0", payload: { arguments: { content: "<p>half" } } })),
  );
  assert.equal(artifactTabs(page.host).length, 1);
  // A `tool_pending_clear` or a stopped turn drops the row.
  await page.render(view(null));
  await flush();
  // No artifact tab stays; only the Overview chip shows.
  assert.deepEqual(artifactTabs(page.host), []);
  assert.ok(!page.host.textContent?.includes("<p>half"));
  await page.unmount();
});

void it("a call's start takes over its placeholder's tab in place, with no new selection or pane open", async () => {
  let opened = 0;
  // The chat keys each card by its call id, so the started call mounts a new card.
  const view = (c: never) => (
    <>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => opened++} />
      <ArtifactCard key={(c as { id: string }).id} call={c} />
    </>
  );
  const pending = call({ id: "pending:0" });
  const started = call({
    id: "c-start",
    payload: { arguments: { title: "Page", kind: "html", content: "<p>" } },
  });
  const page = await mount(view(pending));
  await act(async () => void openArtifact({ id: "a2", title: "Other", kind: "markdown" }));
  assert.equal(opened, 2);
  // The user goes back to Changes, or hides the pane, before the call starts.
  await act(async () => page.host.querySelector<HTMLButtonElement>(TAB)?.click());
  await page.render(view(started));
  await flush();
  assert.deepEqual(artifactTabs(page.host), ["Page", "Other"], "the tab keeps its place");
  assert.equal(
    page.host.querySelector(TAB)?.getAttribute("aria-current"),
    "true",
    "Changes stays selected",
  );
  assert.equal(opened, 2, "the start does not show the pane again");
  await page.unmount();
});

void it("a call's start keeps its placeholder's tab selected when the user stayed on it", async () => {
  let opened = 0;
  const view = (c: never) => (
    <>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => opened++} />
      <ArtifactCard key={(c as { id: string }).id} call={c} />
    </>
  );
  const page = await mount(view(call({ id: "pending:0" })));
  await page.render(
    view(call({ id: "c-stay", payload: { arguments: { title: "Page", kind: "html" } } })),
  );
  await flush();
  const tabs = [...page.host.querySelectorAll(TAB)];
  assert.deepEqual(artifactTabs(page.host), ["Page"]);
  assert.equal(tabs[0]?.getAttribute("aria-current"), "true");
  assert.equal(opened, 1);
  await page.unmount();
});

void it("a call that starts and ends in one render still takes its placeholder's tab in place", async () => {
  // One network chunk can carry tool_start and tool_end, so the started card mounts already done.
  const cases = [
    [
      "error",
      {
        status: "error",
        endedAt: Date.now(),
        payload: { arguments: { title: "Page", kind: "html" } },
      },
    ],
    [
      "save",
      {
        status: "done",
        endedAt: Date.now(),
        payload: {
          arguments: { title: "Page", kind: "html", content: "<p>" },
          result: { id: "a-save", title: "Page", kind: "html", latest_version: 1 },
        },
      },
    ],
  ] as const;
  for (const [name, over] of cases) {
    const view = (c: never) => (
      <>
        <PaneHost changes={<p>{CHANGES_TEXT}</p>} />
        <ArtifactCard key={(c as { id: string }).id} call={c} />
      </>
    );
    const page = await mount(view(call({ id: "pending:0" })));
    await act(async () => void openArtifact({ id: "a2", title: "Other", kind: "markdown" }));
    await act(async () => page.host.querySelector<HTMLButtonElement>(TAB)?.click());
    await page.render(view(call({ id: `c-one-${name}`, ...over })));
    await flush();
    assert.deepEqual(
      artifactTabs(page.host),
      ["Page", "Other"],
      `${name}: the tab keeps its place`,
    );
    if (name === "error") {
      assert.equal(
        page.host.querySelector(TAB)?.getAttribute("aria-current"),
        "true",
        "error: Changes stays selected",
      );
      await act(async () => [...page.host.querySelectorAll<HTMLButtonElement>(TAB)][1]?.click());
      assert.ok(
        page.host.textContent?.includes(msg("artifacts.card_failed")),
        "error: the tab shows the failure",
      );
    }
    await page.unmount();
  }
});

void it("under StrictMode a placeholder's draft tab stays and its start takes it over", async () => {
  const view = (c: never) => (
    <React.StrictMode>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} />
      <ArtifactCard key={(c as { id: string }).id} call={c} />
    </React.StrictMode>
  );
  const page = await mount(view(call({ id: "pending:0" })));
  await flush();
  assert.equal(artifactTabs(page.host).length, 1, "the Writing tab stays");
  await act(async () => void openArtifact({ id: "a2", title: "Other", kind: "markdown" }));
  await act(async () => page.host.querySelector<HTMLButtonElement>(TAB)?.click());
  await page.render(
    view(call({ id: "c-strict", payload: { arguments: { title: "Page", kind: "html" } } })),
  );
  await flush();
  assert.deepEqual(
    artifactTabs(page.host),
    ["Page", "Other"],
    "the started call keeps the tab's place",
  );
  assert.equal(
    page.host.querySelector(TAB)?.getAttribute("aria-current"),
    "true",
    "Changes stays selected",
  );
  await page.unmount();
});

void it("an edit of an artifact with no open tab takes the loaded artifact's title", async () => {
  let state = paneReducer(EMPTY_PANE, {
    type: "draft",
    draft: { callId: "c1", artifactId: "A", title: "", kind: null, content: null },
  });
  state = paneReducer(state, { type: "draft_end", callId: "c1", artifactId: "A", failed: true });
  assert.equal(state.tabs[0]?.title, "");
  state = paneReducer(state, { type: "title", key: "A", title: "Real" });
  assert.equal(state.tabs[0]?.title, "Real");
  assert.equal(
    paneReducer(state, { type: "title", key: "A", title: "" }),
    state,
    "an empty title changes nothing",
  );

  respond = () =>
    Promise.resolve(
      Response.json({ id: "A", title: "Real", kind: "markdown", content: "# x", latest_version: 1 }),
    );
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  const draft = { callId: "c-title", artifactId: "A", title: "", kind: null, content: null };
  await act(async () => publishArtifactDraft(draft));
  await act(async () => endArtifactDraft({ callId: "c-title", artifactId: "A", failed: true }));
  await flush();
  assert.deepEqual(artifactTabs(view.host), ["Real"]);
  respond = RESPOND;
  await view.unmount();
});

void it("a placeholder the turn clears takes its draft tab away", async () => {
  const view = await mount(
    <>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} />
      <ArtifactCard call={call({ id: "pending:1" })} />
    </>,
  );
  assert.equal(artifactTabs(view.host).length, 1);
  await view.render(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  assert.equal(view.host.querySelectorAll(OPEN_CHIP).length, 0);
  await view.unmount();
});

/** Serve a markdown artifact with `latest` versions; `old` answers each read of an old one. */
function serveVersions(latest: number, old: (n: number) => Response | Promise<Response>) {
  const reads: string[] = [];
  // The test catalog has no rail label, and a test must read the number on the rail.
  const messages = (window as unknown as { __APP_MESSAGES__: Record<string, string> })
    .__APP_MESSAGES__;
  messages["optimization.blackbox.versions.label"] = "v{n}";
  respond = (url) => {
    const path = /\/artifacts\/a1(.*)$/.exec(url)?.[1];
    if (path === undefined) return RESPOND(url);
    reads.push(path);
    const n = /^\/versions\/(\d+)$/.exec(path)?.[1];
    if (n) return Promise.resolve(old(Number(n)));
    if (path === "/setup") return Promise.resolve(Response.json({ artifact_id: "a1", state: null }));
    const content = `# v${latest}`;
    return Promise.resolve(
      Response.json({ id: "a1", title: "Plan", kind: "markdown", content, latest_version: latest }),
    );
  };
  return reads;
}
const versionJson = (n: number) =>
  Response.json({
    artifact_id: "a1",
    number: n,
    content: `# v${n}`,
    message_id: null,
    created_at: "",
  });
const railShows = (host: HTMLElement) =>
  /\d+/.exec(host.querySelector("#artifact-version-trigger-a1")?.textContent ?? "")?.[0];
const step = (host: HTMLElement, way: "prev" | "next") =>
  act(async () =>
    host
      .querySelector<HTMLButtonElement>(
        `button[aria-label="${msg(`optimization.blackbox.versions.${way}`)}"]`,
      )
      ?.click(),
  );
const heading = (host: HTMLElement) => host.querySelector("h1")?.textContent;
/** Wait for a body that comes some paints after its data. */
async function until(done: () => unknown) {
  for (let n = 0; n < 100 && !done(); n++)
    await act(() => new Promise<void>((r) => setTimeout(r, 20)));
  assert.ok(done());
}

void it("a failed read of an old version shows the error, keeps the version rail, and reads again on Retry", async () => {
  let fail = true;
  serveVersions(3, (n) => (fail ? new Response("{}", { status: 500 }) : versionJson(n)));
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => void openArtifact({ id: "a1", version: 2 }));
  await flush();
  const failed = () => view.host.textContent?.includes(msg("artifacts.load_failed"));
  assert.ok(failed());
  assert.equal(heading(view.host), undefined, "the latest does not show as version 2");
  assert.equal(railShows(view.host), "2");
  await step(view.host, "next");
  await until(() => heading(view.host) === "v3");
  await step(view.host, "prev");
  await flush();
  assert.ok(failed());
  fail = false;
  await act(async () =>
    [...view.host.querySelectorAll("button")]
      .find((b) => b.textContent === msg("artifacts.retry"))
      ?.click(),
  );
  await until(() => heading(view.host) === "v2");
  assert.ok(!failed());
  respond = RESPOND;
  await view.unmount();
});

void it("a new click on the chat card reads a failed old version again", async () => {
  let fail = true;
  const reads = serveVersions(3, (n) =>
    fail ? new Response("{}", { status: 500 }) : versionJson(n),
  );
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => void openArtifact({ id: "a1", version: 2 }));
  await until(() => view.host.textContent?.includes(msg("artifacts.load_failed")));
  fail = false;
  reads.length = 0;
  await act(async () => void openArtifact({ id: "a1", version: 2 }));
  await until(() => heading(view.host) === "v2");
  assert.equal(reads.filter((path) => path === "/versions/2").length, 1);
  respond = RESPOND;
  await view.unmount();
});

void it("a missing old version shows a deleted artifact as deleted, and else the latest", async () => {
  for (const deleted of [true, false]) {
    const missing = () => new Response("{}", { status: 404 });
    serveVersions(2, missing);
    const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
    await act(async () => void openArtifact({ id: "a1" }));
    await until(() => heading(view.host) === "v2");
    const serve = respond;
    let answer = () => {};
    // The artifact's own read waits, so the test sees the pane between the two answers.
    respond = (url) =>
      url.endsWith("/artifacts/a1")
        ? new Promise((done) => {
            answer = () => done(deleted ? missing() : serve(url));
          })
        : serve(url);
    await step(view.host, "prev");
    await flush();
    await flush();
    assert.equal(heading(view.host), undefined, "the latest does not show as version 1");
    assert.equal(railShows(view.host), "1");
    await act(async () => answer());
    if (deleted) await until(() => view.host.textContent?.includes(msg("artifacts.deleted")));
    else await until(() => heading(view.host) === "v2" && railShows(view.host) === "2");
    respond = RESPOND;
    await view.unmount();
  }
});

void it("the pane reads only the latest version, and an old one once when the user shows it", async () => {
  const reads = serveVersions(3, versionJson);
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => void openArtifact({ id: "a1", version: 3 }));
  await flush();
  assert.deepEqual(reads.splice(0), ["", "/setup"]);
  await step(view.host, "prev");
  await until(() => heading(view.host) === "v2");
  assert.deepEqual(reads.splice(0), ["/versions/2"]);
  await step(view.host, "next");
  await flush();
  await step(view.host, "prev");
  await until(() => heading(view.host) === "v2");
  assert.deepEqual(reads, [], "a step back reads nothing");
  await act(async () => void openArtifact({ id: "a1", version: 2 }));
  await until(() => heading(view.host) === "v2");
  assert.deepEqual(reads, ["", "/setup"], "a reload does not read the old version again");
  respond = RESPOND;
  await view.unmount();
});

void it("quick version clicks end on the last one, and no other version shows under its number", async () => {
  const answers = new Map<number, (r: Response) => void>();
  serveVersions(4, (n) => new Promise((done) => answers.set(n, done)));
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => void openArtifact({ id: "a1" }));
  await flush();
  // Each commit's heading must be the rail's version, or the cover.
  const wrong: string[] = [];
  const watch = new dom.window.MutationObserver(() => {
    const shown = heading(view.host);
    if (shown && shown !== `v${railShows(view.host)}`) wrong.push(shown);
  });
  watch.observe(view.host, { subtree: true, childList: true, characterData: true });
  await step(view.host, "prev");
  // An answer before the next paint must not bring version 4 back.
  await act(async () => answers.get(3)?.(versionJson(3)));
  await until(() => heading(view.host) === "v3");
  await step(view.host, "prev");
  await step(view.host, "prev");
  await flush();
  assert.equal(railShows(view.host), "1");
  assert.equal(heading(view.host), undefined, "the cover shows while version 1 loads");
  await act(async () => answers.get(1)?.(versionJson(1)));
  await flush();
  await act(async () => answers.get(2)?.(versionJson(2)));
  // Time for a wrong paint, if there is one.
  await act(() => new Promise<void>((r) => setTimeout(r, 200)));
  assert.equal(heading(view.host), "v1", "a late answer changes nothing");
  watch.disconnect();
  assert.deepEqual(wrong, []);
  respond = RESPOND;
  await view.unmount();
});

void it("an agent write shows the new version while the user looks at an old one", async () => {
  serveVersions(2, versionJson);
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => void openArtifact({ id: "a1", version: 1 }));
  await until(() => heading(view.host) === "v1");
  const draft = { callId: "c-new", artifactId: "a1", title: "", kind: null, content: "# v3" };
  await act(async () => publishArtifactDraft(draft));
  const reads = serveVersions(3, versionJson);
  await act(async () => void openArtifact({ id: "a1", callId: "c-new" }));
  await until(() => heading(view.host) === "v3");
  assert.equal(railShows(view.host), "3");
  assert.deepEqual(reads, ["", "/setup"]);
  respond = RESPOND;
  await view.unmount();
});

void it("after a call saves, the pane does not show the version before it", async () => {
  let answer = "OLD_TEXT";
  respond = () =>
    answer === "wait"
      ? new Promise<Response>(() => {})
      : Promise.resolve(
          Response.json({
            id: "a1",
            title: "Plan",
            kind: "markdown",
            content: `# ${answer}`,
            latest_version: 1,
          }),
        );
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => void openArtifact({ id: "a1" }));
  await flush();
  assert.ok(view.host.textContent?.includes("OLD_TEXT"));
  await act(async () =>
    publishArtifactDraft({
      callId: "c1",
      artifactId: "a1",
      title: "",
      kind: null,
      content: "# NEW_TEXT",
    }),
  );
  answer = "wait";
  await act(async () => void openArtifact({ id: "a1", callId: "c1" }));
  await flush();
  assert.ok(!view.host.textContent?.includes("OLD_TEXT"), "the old version does not come back");
  await act(async () => void openArtifact({ id: "a1" }));
  await flush();
  assert.ok(!view.host.textContent?.includes("OLD_TEXT"), "a card click does not bring it back");
  await view.unmount();
  respond = RESPOND;
});

void it("code colours follow the language, not only the text", async () => {
  const colours = (host: HTMLElement) => host.querySelectorAll("pre code span").length;
  const view = await mount(<ArtifactCode content={"x = 1\n"} kind="code" title="main.py" />);
  for (let i = 0; i < 20 && colours(view.host) === 0; i++)
    await act(() => new Promise((r) => setTimeout(r, 50)));
  assert.ok(colours(view.host) > 0, "Python gets colours");
  await view.render(<ArtifactCode content={"x = 1\n"} kind="code" title="notes" />);
  assert.equal(colours(view.host), 0, "plain text gets none");
  await view.unmount();
});

const finished = (over: Record<string, unknown> = {}) =>
  call({
    status: "done",
    endedAt: Date.now(),
    payload: { result: { id: "a1", title: "Plan", kind: "markdown", latest_version: 1 } },
    ...over,
  });

void it("Send to agent sends the error and shows the chat", async () => {
  respond = () =>
    Promise.resolve(
      Response.json({
          id: "a1",
          title: "Page @a.ts",
          kind: "html",
          content: "<p>x",
          latest_version: 1,
        }),
    );
  {
    const messages = (window as unknown as { __APP_MESSAGES__: Record<string, string> })
      .__APP_MESSAGES__;
    messages["artifacts.fix_prompt"] = "Fix {title}: {error}";
    const sent: string[] = [];
    let shown = 0;
    const view = await mount(
      <PaneHost
        changes={<p>{CHANGES_TEXT}</p>}
        onSendError={(prompt) => void sent.push(show(prompt))}
        onShowChat={() => void shown++}
      />,
    );
    const opener = document.createElement("button");
    document.body.append(opener);
    opener.focus();
    await act(async () => void openArtifact({ id: "a1" }));
    await flush();
    const iframe = document.querySelector("iframe");
    assert.ok(iframe);
    const token = /,T="([^"]+)"/.exec(iframe.getAttribute("srcdoc") ?? "")?.[1];
    await act(async () => {
      window.dispatchEvent(
        new dom.window.MessageEvent("message", {
          data: { type: FRAME_ERROR, token, message: "boom $deploy" },
          source: iframe.contentWindow,
        }),
      );
    });
    const send = [...document.querySelectorAll("button")].find(
      (b) => b.textContent === msg("artifacts.send_error"),
    );
    assert.ok(send, "the notice has a send button");
    await act(async () => send.click());
    await flush();
    await flush();
    assert.equal(sent.length, 1, "the error goes to the agent");
    // The user wrote neither the title nor the error, so a file or a skill in them does not load.
    assert.equal(sent[0], "Fix ⟦Page @a.ts⟧: ⟦boom $deploy⟧");
    delete messages["artifacts.fix_prompt"];
    assert.equal(shown, 1, "the chat comes on screen");
    opener.remove();
    await view.unmount();
  }
  respond = RESPOND;
});

void it("with no pane on screen a card click opens the artifact full screen", async () => {
  const view = await mount(
    <ArtifactCard
      call={call({
        status: "done",
        endedAt: 0,
        payload: { result: { id: "a9", title: "Solo", kind: "markdown", latest_version: 1 } },
      })}
    />,
  );
  await flush();
  assert.equal(document.querySelector('[role="dialog"]'), null);
  const card = view.host.querySelector<HTMLButtonElement>("button");
  card?.focus();
  await act(async () => card?.click());
  await flush();
  assert.ok(document.querySelector('[role="dialog"]')?.textContent?.includes("Solo"));
  // Focus lands on the back control and opens its tooltip; the first Escape closes the tooltip.
  for (let n = 0; n < 2 && document.querySelector('[role="dialog"]'); n++)
    await act(async () => {
      document.activeElement?.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
  await flush();
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.equal(document.activeElement, card, "focus goes back to the card");
  await view.unmount();
});

void it("a finished card is a button that names the artifact", async () => {
  const view = await mount(<ArtifactCard call={finished({ id: "c-button", endedAt: 0 })} />);
  await flush();
  const button = view.host.querySelector("button");
  assert.equal(button?.getAttribute("data-artifact-card"), "a1:1");
  assert.match(button?.textContent ?? "", /Plan/);
  assert.ok(
    button?.querySelector("[data-open-icon] svg"),
    "an icon, not a word, marks the open action",
  );
  await view.unmount();
});

// SKY-1068: an English title in the Hebrew UI must truncate at its own end, so each card state's title takes its direction from its text.
// SKY-1070: the title box fills the card's width, so a title of the other direction sits at its own start side.
// jsdom does no layout, so the check reads the classes that stretch the title box.
void it("every card state's title takes its direction from its own text and fills the card's width", async () => {
  const TITLE = "A long dashboard for the sales team";
  const titleSpan = (root: ParentNode) => {
    const span = [...root.querySelectorAll("span")].find((s) => s.textContent === TITLE);
    assert.ok(span?.parentElement?.classList.contains("flex"), "the row is a flex box");
    // The title is the row's one growing item, so it fills the card and truncates at its own end.
    for (const name of ["flex-1", "min-w-0", "truncate"])
      assert.ok(span?.classList.contains(name), name);
    return span;
  };
  const markup = (c: never) => {
    const box = document.createElement("div");
    box.innerHTML = renderToStaticMarkup(<ArtifactCard call={c} />);
    return box;
  };
  const result = { id: "a1", title: TITLE, kind: "markdown", latest_version: 1 };
  const states = {
    writing: markup(call({ id: "c-dir-run", payload: { arguments: { title: TITLE } } })),
    failed: markup(call({ status: "error", endedAt: 0, payload: { arguments: { title: TITLE } } })),
  };
  for (const [state, box] of Object.entries(states))
    assert.equal(titleSpan(box)?.getAttribute("dir"), "auto", state);

  const view = await mount(
    <ArtifactCard call={finished({ id: "c-dir-button", endedAt: 0, payload: { result } })} />,
  );
  await flush();
  assert.ok(view.host.querySelector("button"));
  assert.equal(titleSpan(view.host)?.getAttribute("dir"), "auto", "button");
  await view.unmount();
});

// One agent turn makes one version, so a turn shows one card for each artifact: its last good write.
void it("only the last good write of an artifact in one turn keeps its card", () => {
  const isArtifact = (tool: string) => tool.endsWith("_artifact");
  const write = (id: string, artifact: string, status = "done") => ({
    tool: "update_artifact",
    id,
    status,
    payload: { result: { id: artifact } },
  });
  const messages = [
    { role: "assistant", toolCalls: [write("old", "a1")] },
    { role: "user", toolCalls: [] },
    { role: "assistant", toolCalls: [write("c1", "a1"), write("c2", "b1"), write("c3", "a1")] },
    { role: "assistant", toolCalls: [write("c4", "a1"), write("c5", "a1", "error")] },
  ];
  const replaced = replacedArtifactCalls(messages as never, isArtifact);
  assert.deepEqual([...replaced].sort(), ["c1", "c3"]);
});

// Edits that still load have no artifact id; a run of them shows one loading card, not one per edit.
void it("loading edits of one turn share one card", () => {
  const isArtifact = (tool: string) => tool.endsWith("_artifact");
  const loading = (id: string, tool = "update_artifact") => ({ tool, id, status: "running" });
  const done = (id: string, artifact: string) => ({
    tool: "update_artifact",
    id,
    status: "done",
    payload: { result: { id: artifact } },
  });
  const run = (calls: object[]) =>
    [
      ...replacedArtifactCalls([{ role: "assistant", toolCalls: calls }] as never, isArtifact),
    ].sort();

  assert.deepEqual(run([loading("p1"), loading("p2"), loading("p3")]), ["p1", "p2"]);
  assert.deepEqual(run([done("c1", "a1"), loading("p1"), loading("p2")]), ["c1", "p1"]);
  assert.deepEqual(run([loading("p1"), done("c1", "a1")]), ["p1"]);
  // A create that still loads makes a new artifact, so it keeps its card.
  assert.deepEqual(run([done("c1", "a1"), loading("p1", "create_artifact")]), []);
});

// SKY-1070: Chromium gives dir="auto" "ltr" to text with no letter, so a title like "2026" gets no dir and keeps the UI direction.
void it("a card title with no letter has no dir of its own", () => {
  for (const title of ["2026", "📊 1.0"]) {
    const box = document.createElement("div");
    const result = { id: "a1", title, kind: "markdown", latest_version: 1 };
    box.innerHTML = renderToStaticMarkup(
      <ArtifactCard call={call({ status: "done", endedAt: 0, payload: { result } }) as never} />,
    );
    const span = [...box.querySelectorAll("span")].find((s) => s.textContent === title);
    assert.ok(span, title);
    assert.equal(span.getAttribute("dir"), null, title);
  }
});

void it("no version menu shows while the artifact loads", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => void openArtifact({ id: "a1", version: 1 }));
  assert.ok(view.host.textContent?.includes(msg("artifacts.loading")));
  assert.equal(view.host.querySelector("#artifact-version-trigger-a1"), null);
  await view.unmount();
});

void it("a pane in a hidden wizard step takes no card click; the card opens its own dialog", async () => {
  let opened = 0;
  const view = await mount(
    <>
      <div hidden>
        <PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => opened++} />
      </div>
      <ArtifactCard call={finished({ id: "c-hidden", endedAt: 0 })} />
    </>,
  );
  await flush();
  await act(async () =>
    view.host.querySelector<HTMLButtonElement>("button[data-artifact-card]")?.click(),
  );
  await flush();
  assert.equal(opened, 0);
  assert.equal(view.host.querySelectorAll(OPEN_CHIP).length, 0);
  assert.ok(document.querySelector('[role="dialog"]'));
  await view.unmount();
});

void it("a placeholder id that comes back in the next turn shows the pane again", async () => {
  let opened = 0;
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => opened++} />);
  const draft = { callId: "pending:0", artifactId: null, title: "", kind: null, content: null };
  for (let turn = 0; turn < 2; turn++) {
    await act(async () => publishArtifactDraft(draft));
    await act(async () =>
      endArtifactDraft({ callId: "pending:0", artifactId: null, failed: false }),
    );
  }
  assert.equal(opened, 2);
  await view.unmount();
});

void it("a draft that the pane keeps closed does not ask to show the pane", async () => {
  let opened = 0;
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => opened++} />);
  const draft = (callId: string) => ({
    callId,
    artifactId: "a1",
    title: "T",
    kind: "html" as const,
    content: callId,
  });
  await act(async () => publishArtifactDraft(draft("c1")));
  assert.equal(opened, 1);
  const close = view.host.querySelector<HTMLButtonElement>(
    `button[aria-label="${formatMsg("artifacts.close_tab", { title: "T" })}"]`,
  );
  assert.ok(close);
  await act(async () => close.click());
  await act(async () => publishArtifactDraft(draft("c2")));
  assert.equal(view.host.querySelectorAll(OPEN_CHIP).length, 0, "the closed artifact stays closed");
  assert.equal(opened, 1);
  await view.unmount();
});

void it("a saved write that never finished shows as failed and does not open the pane", async () => {
  let opened = 0;
  const view = await mount(
    <>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => opened++} />
      <ArtifactCard call={finished({ id: "c-saved", endedAt: null })} />
    </>,
  );
  await flush();
  assert.equal(opened, 0);
  assert.equal(view.host.querySelector("button[data-artifact-card]"), null);
  assert.ok(view.host.textContent?.includes(msg("artifacts.card_failed")));
  await view.unmount();
});

void it("a draft from a hidden wizard step does not ask to show the pane", async () => {
  let opened = 0;
  const view = await mount(
    <div hidden>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => opened++} />
    </div>,
  );
  const draft = {
    callId: "c-hidden-draft",
    artifactId: null,
    title: "",
    kind: null,
    content: null,
  };
  await act(async () => publishArtifactDraft(draft));
  assert.equal(opened, 0);
  await act(async () =>
    endArtifactDraft({ callId: "c-hidden-draft", artifactId: null, failed: false }),
  );
  await view.unmount();
});

void it("a draft that starts in a hidden step does not show the pane when the step comes back", async () => {
  let opened = 0;
  const pane = (hidden: boolean) => (
    <div hidden={hidden}>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => opened++} />
    </div>
  );
  const view = await mount(pane(true));
  const draft = { callId: "c-hidden-back", artifactId: null, title: "", kind: null, content: null };
  await act(async () => publishArtifactDraft(draft));
  await view.render(pane(false));
  await act(async () => publishArtifactDraft({ ...draft, content: "# x" }));
  assert.equal(opened, 0);
  await act(async () =>
    endArtifactDraft({ callId: "c-hidden-back", artifactId: null, failed: false }),
  );
  await view.unmount();
});

void it("a writing tab that the user closes stays closed until its call ends", () => {
  const draft = (callId: string, content: string, replaces?: string) =>
    ({
      type: "draft",
      draft: { callId, artifactId: null, title: "T", kind: "html", content, replaces },
    }) as const;
  let state = paneReducer(EMPTY_PANE, draft("c1", "<p>"));
  state = paneReducer(state, { type: "close", key: "draft:c1" });
  state = paneReducer(state, draft("c1", "<p>more"));
  assert.deepEqual(state.tabs, []);
  assert.equal(state.selected, CHANGES_TAB);
  // The saved artifact still opens once its call ends.
  state = paneReducer(state, { type: "open", id: "a1", callId: "c1", title: "T" });
  assert.deepEqual(
    state.tabs.map((t) => t.key),
    ["a1"],
  );
  // A started call that takes over a closed placeholder stays closed too.
  state = paneReducer(state, draft("pending:0", ""));
  state = paneReducer(state, { type: "close", key: "draft:pending:0" });
  state = paneReducer(state, draft("c2", "<p>", "pending:0"));
  assert.deepEqual(
    state.tabs.map((t) => t.key),
    ["a1"],
  );
  state = paneReducer(state, { type: "draft_end", callId: "c2", artifactId: null, failed: true });
  assert.deepEqual(
    state.tabs.map((t) => t.key),
    ["a1"],
  );
  // The next turn's placeholder opens a tab again.
  state = paneReducer(state, draft("pending:0", ""));
  assert.deepEqual(
    state.tabs.map((t) => t.key),
    ["a1", "draft:pending:0"],
  );
});

void it("a placeholder the turn clears while it is selected gives the view back to Changes", () => {
  const draft = {
    type: "draft",
    draft: { callId: "pending:0", artifactId: null, title: "T", kind: "html", content: "" },
  } as const;
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1", title: "A" });
  state = paneReducer(state, draft);
  assert.equal(state.selected, "draft:pending:0");
  state = paneReducer(state, {
    type: "draft_end",
    callId: "pending:0",
    artifactId: null,
    failed: false,
  });
  assert.deepEqual(
    state.tabs.map((t) => t.key),
    ["a1"],
  );
  assert.equal(state.selected, CHANGES_TAB);
});

void it("a writing tab the user closed and opened again shows the running call's draft", () => {
  const draft = (content: string) =>
    ({
      type: "draft",
      draft: { callId: "c1", artifactId: "a1", title: "", kind: null, content },
    }) as const;
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1", title: "A" });
  state = paneReducer(state, draft("one"));
  state = paneReducer(state, { type: "close", key: "a1" });
  state = paneReducer(state, draft("two"));
  assert.deepEqual(state.tabs, []);
  // The call sends its text once, so the reopened tab shows it with no new chunk.
  state = paneReducer(state, { type: "open", id: "a1" });
  assert.equal(state.tabs[0]?.writing, true);
  assert.equal(state.tabs[0]?.callId, "c1");
  assert.equal(state.tabs[0]?.draft, "two");
  // The next chunk does not take the user back from Changes.
  state = paneReducer(state, { type: "select", key: CHANGES_TAB });
  state = paneReducer(state, draft("three"));
  assert.equal(state.selected, CHANGES_TAB);
  assert.equal(state.tabs[0]?.writing, true);
  assert.equal(state.tabs[0]?.draft, "three");
  assert.deepEqual(state.closed, []);
});

void it("a closed tab stays closed while two calls write it, and a card click shows the newest", () => {
  const draft = (callId: string, content: string) =>
    ({
      type: "draft",
      draft: { callId, artifactId: "a1", title: "", kind: null, content },
    }) as const;
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1", title: "A" });
  state = paneReducer(state, draft("c1", "one"));
  state = paneReducer(state, { type: "close", key: "a1" });
  state = paneReducer(state, draft("c2", "two"));
  state = paneReducer(state, draft("c1", "one more"));
  assert.deepEqual(state.tabs, []);
  assert.equal(state.selected, CHANGES_TAB);
  state = paneReducer(state, { type: "open", id: "a1" });
  assert.equal(state.tabs[0]?.callId, "c2");
  assert.equal(state.tabs[0]?.draft, "two");
  assert.deepEqual(state.closed, []);
});

void it("an older call's save of a closed tab shows the newer call that still writes it", () => {
  const draft = (callId: string, content: string) =>
    ({
      type: "draft",
      draft: { callId, artifactId: "a1", title: "", kind: null, content },
    }) as const;
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1", title: "A" });
  state = paneReducer(state, draft("c1", "one"));
  state = paneReducer(state, { type: "close", key: "a1" });
  state = paneReducer(state, draft("c2", "two"));
  state = paneReducer(state, { type: "close", key: "a1" });
  state = paneReducer(state, { type: "open", id: "a1", callId: "c1" });
  assert.equal(state.tabs[0]?.writing, true);
  assert.equal(state.tabs[0]?.callId, "c2");
  assert.equal(state.tabs[0]?.draft, "two");
  assert.deepEqual(state.closed, []);
  state = paneReducer(state, { type: "open", id: "a1", callId: "c2" });
  assert.equal(state.tabs[0]?.writing, false);
});

void it("a card click while a call writes selects the tab and keeps the draft", () => {
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "a1", title: "A" });
  state = paneReducer(state, {
    type: "draft",
    draft: { callId: "c2", artifactId: "a1", title: "", kind: null, content: "x" },
  });
  state = paneReducer(state, { type: "select", key: CHANGES_TAB });
  state = paneReducer(state, { type: "open", id: "a1", version: 1 });
  assert.equal(state.selected, "a1");
  assert.equal(state.tabs[0]?.writing, true);
  assert.equal(state.tabs[0]?.callId, "c2");
  assert.equal(state.tabs[0]?.draft, "x");
});

void it("a started call that takes over a closed placeholder stays closed when it drafts again", () => {
  const draft = {
    type: "draft",
    draft: {
      callId: "c1",
      artifactId: "x",
      title: "",
      kind: null,
      content: "new",
      replaces: "pending:0",
    },
  } as const;
  let state = paneReducer(EMPTY_PANE, { type: "open", id: "x", title: "X" });
  state = paneReducer(state, {
    type: "draft",
    draft: { callId: "pending:0", artifactId: null, title: "", kind: null, content: null },
  });
  state = paneReducer(state, { type: "close", key: "draft:pending:0" });
  state = paneReducer(state, { type: "select", key: CHANGES_TAB });
  state = paneReducer(state, draft);
  // Under StrictMode, or on any second publish, the same draft comes again.
  state = paneReducer(state, draft);
  assert.equal(state.selected, CHANGES_TAB);
  assert.equal(state.tabs[0]?.writing, false);
});

void it("a placeholder id that a later turn uses again gets its own view", () => {
  const placeholder = {
    type: "draft",
    draft: { callId: "pending:0", artifactId: null, title: "", kind: null, content: null },
  } as const;
  let state = paneReducer(EMPTY_PANE, placeholder);
  state = paneReducer(state, {
    type: "draft",
    draft: {
      callId: "c1",
      artifactId: null,
      title: "A",
      kind: "html",
      content: "",
      replaces: "pending:0",
    },
  });
  state = paneReducer(state, { type: "open", id: "a1", callId: "c1", title: "A" });
  state = paneReducer(state, placeholder);
  assert.deepEqual(
    state.tabs.map((t) => t.key),
    ["a1", "draft:pending:0"],
  );
  const [a, b] = state.tabs;
  assert.notEqual(a?.slot, b?.slot);
});

void it("a focused writing tab keeps the focus through its takeover and save", async () => {
  const view = (c: never) => (
    <>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} />
      <ArtifactCard key={(c as { id: string }).id} call={c} />
    </>
  );
  const page = await mount(view(call({ id: "pending:0" })));
  await flush();
  const tab = () =>
    page.host.querySelector<HTMLButtonElement>('[role="group"] > div > button:first-child');
  const button = tab();
  assert.ok(button);
  button.focus();
  await page.render(
    view(call({ id: "c-focus", payload: { arguments: { title: "Page", kind: "html" } } })),
  );
  await flush();
  await page.render(
    view(
      call({
        id: "c-focus",
        status: "done",
        endedAt: Date.now(),
        payload: {
          arguments: { title: "Page", kind: "html", content: "<p>" },
          result: { id: "a-focus", title: "Page", kind: "html", latest_version: 1 },
        },
      }),
    ),
  );
  await flush();
  assert.equal(tab(), button);
  assert.equal(document.activeElement, button);
  await page.unmount();
});

void it("a saved call from another chat does not take a running placeholder's tab", async () => {
  const view = (c: never) => (
    <>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} />
      <ArtifactCard key={(c as { id: string }).id} call={c} />
    </>
  );
  const page = await mount(view(call({ id: "pending:0" })));
  await flush();
  assert.ok(page.host.textContent?.includes(msg("artifacts.writing")));
  await page.render(
    view(
      call({
        id: "c-stale",
        status: "done",
        endedAt: 1,
        payload: {
          arguments: { title: "Page", kind: "html", content: "<p>" },
          result: { id: "a-stale", title: "Page", kind: "html", latest_version: 1 },
        },
      }),
    ),
  );
  await flush();
  assert.equal(
    page.host.querySelectorAll(OPEN_CHIP).length,
    0,
    "the placeholder's tab goes, and nothing opens",
  );
  await page.unmount();
});

void it("a fresh card opens its artifact in a pane that mounts in the same commit after it", async () => {
  const view = await mount(
    <>
      <ArtifactCard
        call={call({
          id: "c-same-commit",
          status: "done",
          endedAt: Date.now(),
          payload: { result: { id: "a1", title: "Plan", kind: "markdown", latest_version: 1 } },
        })}
      />
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} />
    </>,
  );
  await flush();
  assert.deepEqual(artifactTabs(view.host), ["Plan"]);
  await view.unmount();
});

void it("a hidden pane still records the tab that a finished call opens", async () => {
  let opened = 0;
  const view = await mount(
    <div hidden>
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => opened++} />
    </div>,
  );
  await act(async () => void openArtifact({ id: "a1", callId: "c-hidden-open", title: "Plan" }));
  assert.deepEqual(artifactTabs(view.host), ["Plan"]);
  assert.equal(opened, 0);
  await view.unmount();
});

void it("an SVG link has no target, so a click cannot move the frame", async () => {
  const svg =
    '<svg xmlns:xlink="http://www.w3.org/1999/xlink"><a href="#x"><text>t</text></a>' +
    '<a xlink:href=" #y"><text>u</text></a><a href="https://example.test/"><text>v</text></a>' +
    '<a xlink:href="http://example.test/"><text>w</text></a><use href="&#1;#c"/>' +
    '<linearGradient id="g" href="#x"/><defs><circle id="c" r="5"/></defs><use href="#c"/>' +
    '<use xlink:href="data:image/svg+xml,<svg/>#c"/><use href="https://example.test/i.svg#c"/></svg>';
  const view = await mount(
    <ArtifactPreview kind="svg" content={svg} title="Logo" onError={() => {}} />,
  );
  const doc = view.host.querySelector("iframe")?.getAttribute("srcdoc") ?? "";
  assert.ok(doc.includes("<text>t</text>"));
  // The SVG frame has no hook, so a page that never ends its load would stay on screen.
  assert.doesNotMatch(doc, /<a[^>]*href/);
  // Only links lose a fragment target; a gradient still points at its source.
  assert.match(doc, /<lineargradient id="g" href="#x"/i);
  // A shape reused from the same SVG stays; a use of another file loses its target.
  assert.match(doc, /<use href="#c"><\/use>/);
  assert.equal(doc.match(/<use/g)?.length, 4);
  // The URL parser trims a leading control character, so that use is local too.
  assert.equal(doc.match(/<use[^>]*href/g)?.length, 2);
  await view.unmount();
  // The strip is local to this preview; other sanitizing keeps fragment links.
  const DOMPurify = (await import("dompurify")).default;
  assert.match(DOMPurify.sanitize('<a href="#x">x</a>'), /href="#x"/);
});

void it("an old version opens as asked, and an unknown version opens the latest", async () => {
  serveVersions(2, versionJson);
  for (const [n, shown] of [
    [1, 1],
    [2, 2],
    [3, 2],
  ] as const) {
    const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
    await act(async () => void openArtifact({ id: "a1", version: n }));
    await until(() => heading(view.host) === `v${shown}`);
    assert.ok(!view.host.textContent?.includes(msg("artifacts.loading")), `version ${n} loads`);
    assert.ok(view.host.querySelector("#artifact-version-trigger-a1"), `version ${n} has the menu`);
    await view.unmount();
  }
  respond = RESPOND;
});

void it("the preview frame runs scripts only in an opaque origin, and SVG runs none", async () => {
  for (const [kind, content, sandbox] of [
    ["html", "<p>Hi</p>", "allow-scripts"],
    ["react", "export default function App() { return <p>Hi</p>; }", "allow-scripts"],
    ["diagram", "graph TD; A-->B", "allow-scripts"],
    ["svg", '<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>', ""],
  ] as const) {
    const view = await mount(
      <ArtifactFrame kind={kind} content={content} title="T" onError={() => {}} />,
    );
    const iframe = view.host.querySelector("iframe");
    assert.ok(iframe, kind);
    assert.equal(iframe.getAttribute("sandbox"), sandbox, kind);
    assert.doesNotMatch(iframe.getAttribute("sandbox") ?? "", /allow-same-origin/, kind);
    await view.unmount();
  }
});

void it("a preview that moves its frame to another page loses the frame and reports it", async () => {
  const errors: string[] = [];
  const frame = (content: string) => (
    <ArtifactFrame kind="html" content={content} title="T" onError={(m) => errors.push(m)} />
  );
  const view = await mount(frame("<script>location.replace('https://outside.test/')</script>"));
  // jsdom loads the srcdoc document itself but runs none of its scripts, so the test posts the ready message.
  await flush();
  const iframe = view.host.querySelector("iframe");
  assert.ok(iframe, "the first load keeps the frame");
  assert.ok(
    view.host.querySelector('[role="status"]'),
    "the cover stays until the document says it loaded",
  );
  const token = /,T="([^"]+)"/.exec(iframe.getAttribute("srcdoc") ?? "")?.[1];
  await act(async () => {
    window.dispatchEvent(
      new dom.window.MessageEvent("message", {
        data: { type: FRAME_READY, token },
        source: iframe.contentWindow,
      }),
    );
  });
  assert.equal(view.host.querySelector('[role="status"]'), null);
  assert.deepEqual(errors, []);
  // A second load of the same document is another page in the frame.
  await act(
    async () => void view.host.querySelector("iframe")?.dispatchEvent(new dom.window.Event("load")),
  );
  await flush();
  assert.equal(view.host.querySelector("iframe"), null, "the outside page does not stay on screen");
  assert.deepEqual(errors, [msg("artifacts.frame_navigated")]);
  // New content gets a new frame.
  await view.render(frame("<p>fixed"));
  assert.ok(view.host.querySelector("iframe"));
  await view.unmount();
});

void it("a frame that moves to another page closes its open job question", async () => {
  // A document.open() clears the page's leave listener, so no leave message comes before the move.
  const asked: string[] = [];
  const closed: string[] = [];
  const onAsk = (event: Event) => asked.push((event as CustomEvent<{ id: string }>).detail.id);
  const onClose = (event: Event) => closed.push((event as CustomEvent<string>).detail);
  window.addEventListener(ARTIFACT_QUESTION_EVENT, onAsk);
  window.addEventListener(ARTIFACT_QUESTION_CLOSE_EVENT, onClose);
  const view = await mount(
    <ArtifactFrame kind="html" content="<p>x" title="T" artifactId="a1" onError={() => {}} />,
  );
  await flush();
  const iframe = view.host.querySelector("iframe");
  assert.ok(iframe);
  const token = /,T="([^"]+)"/.exec(iframe.getAttribute("srcdoc") ?? "")?.[1];
  const post = (data: unknown) =>
    act(async () => {
      window.dispatchEvent(
        new dom.window.MessageEvent("message", { data, source: iframe.contentWindow }),
      );
    });
  await post({ type: FRAME_READY, token });
  await post({
    type: BRIDGE_REQUEST,
    token,
    id: "r1",
    method: "jobs.start",
    params: { kind: "script", command: "ls" },
  });
  assert.equal(asked.length, 1, "the start asks in the chat");
  await act(async () => void iframe.dispatchEvent(new dom.window.Event("load")));
  await flush();
  assert.equal(view.host.querySelector("iframe"), null, "the frame goes");
  assert.deepEqual(closed, asked, "the question closes with the frame");
  window.removeEventListener(ARTIFACT_QUESTION_EVENT, onAsk);
  window.removeEventListener(ARTIFACT_QUESTION_CLOSE_EVENT, onClose);
  await view.unmount();
});

void it("a frame whose document leaves is hidden at once and goes when no ready message comes", async () => {
  // A script can move the frame to a page that never ends its load.
  const errors: string[] = [];
  const view = await mount(
    <ArtifactFrame kind="html" content="<p>x" title="T" onError={(m) => errors.push(m)} />,
  );
  const iframe = view.host.querySelector("iframe");
  assert.ok(iframe);
  const token = /,T="([^"]+)"/.exec(iframe.getAttribute("srcdoc") ?? "")?.[1];
  assert.ok(token);
  assert.ok(
    iframe.getAttribute("srcdoc")?.includes(`"${FRAME_LEFT}"`),
    "the document posts when it leaves",
  );
  const post = (data: unknown, source: unknown) =>
    act(async () => {
      window.dispatchEvent(
        new dom.window.MessageEvent("message", { data, source: source as Window }),
      );
    });
  await post({ type: FRAME_LEFT, token: "other" }, iframe.contentWindow);
  await post({ type: FRAME_LEFT, token }, window);
  assert.ok(view.host.querySelector("iframe"), "a wrong token or a wrong source keeps the frame");
  assert.deepEqual(errors, []);
  await post({ type: FRAME_LEFT, token }, iframe.contentWindow);
  assert.ok(view.host.querySelector('[role="status"]'), "the other page is covered at once");
  assert.ok(
    view.host.querySelector("iframe")?.hasAttribute("inert"),
    "the other page gets no clicks or keys",
  );
  assert.deepEqual(errors, []);
  await act(() => new Promise((r) => setTimeout(r, 5100)));
  assert.equal(view.host.querySelector("iframe"), null, "the frame goes");
  assert.deepEqual(errors, [msg("artifacts.frame_navigated")]);
  await view.unmount();
});

void it("a document that reloads itself shows again when it says it loaded", async () => {
  // A game's "Play again" button often calls location.reload().
  const errors: string[] = [];
  const view = await mount(
    <ArtifactFrame kind="html" content="<p>x" title="T" onError={(m) => errors.push(m)} />,
  );
  await flush();
  const iframe = view.host.querySelector("iframe");
  assert.ok(iframe);
  const token = /,T="([^"]+)"/.exec(iframe.getAttribute("srcdoc") ?? "")?.[1];
  const post = (type: string) =>
    act(async () => {
      window.dispatchEvent(
        new dom.window.MessageEvent("message", {
          data: { type, token },
          source: iframe.contentWindow,
        }),
      );
    });
  await post(FRAME_READY);
  await post(FRAME_LEFT);
  await act(async () => void iframe.dispatchEvent(new dom.window.Event("load")));
  await post(FRAME_READY);
  await act(() => new Promise((r) => setTimeout(r, 2100)));
  assert.equal(view.host.querySelector("iframe"), iframe, "the same frame stays");
  assert.equal(view.host.querySelector('[role="status"]'), null, "the frame shows");
  // The leave message and the next load can both come before React renders.
  await act(async () => {
    window.dispatchEvent(
      new dom.window.MessageEvent("message", {
        data: { type: FRAME_LEFT, token },
        source: iframe.contentWindow,
      }),
    );
    iframe.dispatchEvent(new dom.window.Event("load"));
  });
  await post(FRAME_READY);
  assert.equal(view.host.querySelector("iframe"), iframe, "a fast reload keeps the frame");
  // The load and the leave message come from different task sources, so the load can come first.
  await act(async () => {
    iframe.dispatchEvent(new dom.window.Event("load"));
    window.dispatchEvent(
      new dom.window.MessageEvent("message", {
        data: { type: FRAME_LEFT, token },
        source: iframe.contentWindow,
      }),
    );
  });
  await flush();
  await post(FRAME_READY);
  assert.equal(
    view.host.querySelector("iframe"),
    iframe,
    "a load before its leave message keeps the frame",
  );
  assert.deepEqual(errors, []);
  await view.unmount();
});

void it("a preview error notice goes when the preview mounts again", async () => {
  respond = () =>
    Promise.resolve(
      Response.json({
          id: "a1",
          title: "Page",
          kind: "html",
          content: "<p>x",
          latest_version: 1,
        }),
    );
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => void openArtifact({ id: "a1" }));
  await flush();
  const iframe = view.host.querySelector("iframe");
  assert.ok(iframe);
  const token = /,T="([^"]+)"/.exec(iframe.getAttribute("srcdoc") ?? "")?.[1];
  await act(async () => {
    window.dispatchEvent(
      new dom.window.MessageEvent("message", {
        data: { type: FRAME_ERROR, token, message: "boom" },
        source: iframe.contentWindow,
      }),
    );
  });
  assert.ok(view.host.textContent?.includes("boom"));
  const [preview, code] = view.host.querySelectorAll<HTMLButtonElement>('[role="radio"]');
  await act(async () => void code?.click());
  await act(async () => void preview?.click());
  assert.ok(view.host.querySelector("iframe"));
  assert.ok(!view.host.textContent?.includes("boom"));
  await view.unmount();
  respond = RESPOND;
});

void it("the preview keeps running under the code, so going back does not load it again", async () => {
  respond = () =>
    Promise.resolve(
      Response.json({ id: "a1", title: "Page", kind: "html", content: "<p>x", latest_version: 1 }),
    );
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => void openArtifact({ id: "a1" }));
  await flush();
  const iframe = view.host.querySelector("iframe");
  assert.ok(iframe);
  assert.equal(view.host.querySelector("pre"), null, "no code before its first look");
  const [preview, code] = view.host.querySelectorAll<HTMLButtonElement>('[role="radio"]');
  await act(async () => void code?.click());
  assert.ok(view.host.querySelector("pre"));
  assert.ok(iframe.closest("[inert].invisible"), "the covered preview takes no input");
  await act(async () => void preview?.click());
  assert.equal(view.host.querySelector("iframe"), iframe);
  assert.equal(iframe.closest(".invisible"), null);
  await view.unmount();
  respond = RESPOND;
});

void it("the old version stays on screen until the new one is ready, then goes", async () => {
  const errors: string[] = [];
  const page = (content: string) => (
    <ArtifactFrame kind="html" content={content} title="T" onError={(m) => errors.push(m)} />
  );
  const view = await mount(page("<p>one"));
  const post = async (iframe: HTMLIFrameElement | undefined, data: object) => {
    const token = /,T="([^"]+)"/.exec(iframe?.getAttribute("srcdoc") ?? "")?.[1];
    await act(async () => {
      window.dispatchEvent(
        new dom.window.MessageEvent("message", {
          data: { ...data, token },
          source: iframe?.contentWindow,
        }),
      );
    });
  };
  const settle = () => act(async () => void (await new Promise((done) => setTimeout(done, 250))));
  const one = view.host.querySelector("iframe") ?? undefined;
  await post(one, { type: FRAME_READY });
  await settle();
  await view.render(page("<p>two"));
  const [kept, two] = view.host.querySelectorAll("iframe");
  assert.equal(kept, one, "the old frame does not load again");
  assert.ok(two?.closest(".opacity-0"), "the new frame waits");
  await post(one, { type: FRAME_ERROR, message: "late" });
  assert.deepEqual(errors, [], "the old version's error is not the new one's");
  await post(two, { type: FRAME_READY });
  assert.equal(two?.closest(".opacity-0"), null);
  await settle();
  assert.deepEqual([...view.host.querySelectorAll("iframe")], [two]);
  await view.unmount();
});

void it("a frame that loads another page before its own document loads never shows it", async () => {
  // A script can move the frame while a slow script still holds the document's load, so the
  // only load is the other page's and the document sends no leave message.
  const errors: string[] = [];
  const view = await mount(
    <ArtifactFrame kind="html" content="<p>x" title="T" onError={(m) => errors.push(m)} />,
  );
  await flush();
  const iframe = view.host.querySelector("iframe");
  assert.ok(iframe);
  // A ready message with another token is not this document's.
  await act(async () => {
    window.dispatchEvent(
      new dom.window.MessageEvent("message", {
        data: { type: FRAME_READY, token: "x" },
        source: iframe.contentWindow,
      }),
    );
  });
  assert.ok(view.host.querySelector('[role="status"]'), "the other page stays covered");
  await act(() => new Promise((r) => setTimeout(r, 2100)));
  assert.equal(view.host.querySelector("iframe"), null, "the frame goes");
  assert.deepEqual(errors, [msg("artifacts.frame_navigated")]);
  await view.unmount();
});

void it("a frame error with no text shows the translated fallback", async () => {
  const errors: string[] = [];
  const view = await mount(
    <ArtifactFrame kind="html" content="<p>x" title="T" onError={(m) => errors.push(m)} />,
  );
  const iframe = view.host.querySelector("iframe");
  assert.ok(iframe);
  const token = /,T="([^"]+)"/.exec(iframe.getAttribute("srcdoc") ?? "")?.[1];
  await act(async () => {
    window.dispatchEvent(
      new dom.window.MessageEvent("message", {
        data: { type: FRAME_ERROR, token, message: "" },
        source: iframe.contentWindow,
      }),
    );
  });
  assert.deepEqual(errors, [msg("artifacts.preview_error_unknown")]);
  await view.unmount();
});

void it("a new document gets a new token, so a late error from the old one is ignored", async () => {
  const errors: string[] = [];
  const frame = (content: string) => (
    <ArtifactFrame kind="html" content={content} title="T" onError={(m) => errors.push(m)} />
  );
  const view = await mount(frame("<p>old"));
  const iframe = () => view.host.querySelector("iframe");
  const tokenOf = () => /,T="([^"]+)"/.exec(iframe()?.getAttribute("srcdoc") ?? "")?.[1];
  const oldToken = tokenOf();
  assert.ok(oldToken);
  await view.render(frame("<p>new"));
  const post = (token: string | undefined, message: string) =>
    act(async () => {
      window.dispatchEvent(
        new dom.window.MessageEvent("message", {
          data: { type: FRAME_ERROR, token, message },
          source: iframe()?.contentWindow,
        }),
      );
    });
  await post(oldToken, "old error");
  await post(tokenOf(), "new error");
  assert.deepEqual(errors, ["new error"]);
  await view.unmount();
});

void it("the pane's frame gets the artifact's id, so a bridge call reaches that artifact's routes", async () => {
  const urls: string[] = [];
  respond = (url) => {
    urls.push(url);
    if (url.includes("/bridge/")) return Promise.resolve(Response.json({ key: "k", value: null }));
    if (url.includes("/artifacts/a1"))
      return Promise.resolve(
        Response.json({
          id: "a1",
          title: "Page",
          kind: "html",
          content: "<p>Hi",
          latest_version: 1,
        }),
      );
    return RESPOND(url);
  };
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => void openArtifact({ id: "a1", version: 1 }));
  await flush();
  const iframe = view.host.querySelector("iframe");
  assert.ok(iframe, "the html artifact draws in a frame");
  const token = /,T="([^"]+)"/.exec(iframe.getAttribute("srcdoc") ?? "")?.[1];
  assert.ok(token);
  await act(async () => {
    window.dispatchEvent(
      new dom.window.MessageEvent("message", {
        data: {
          type: "skynet-bridge-request",
          token,
          id: "c1",
          method: "storage.get",
          params: { key: "k" },
        },
        source: iframe.contentWindow,
      }),
    );
  });
  await flush();
  assert.ok(
    urls.some((url) => url.includes("/artifacts/a1/bridge/storage?key=k")),
    `the bridge called the artifact's route: ${urls.join(", ")}`,
  );
  respond = RESPOND;
  await view.unmount();
});

void it("the header shows no title or kind label, only its controls, with the versions first", async () => {
  const view = await mount(
    <ArtifactHeader
      title="A long artifact title"
      kind="html"
      content="<p>"
      view="preview"
      onView={() => {}}
      versions={<button type="button" aria-label="v" />}
    />,
  );
  assert.equal(view.host.querySelector("h2"), null);
  assert.ok(!view.host.textContent?.includes("A long artifact title"));
  assert.ok(!view.host.textContent?.includes(msg("artifacts.kind.html")));
  const labels = [...view.host.querySelectorAll("button")].map(
    (b) => b.getAttribute("aria-label") ?? b.textContent,
  );
  assert.deepEqual(labels, [
    "v",
    msg("artifacts.preview"),
    msg("artifacts.code"),
    msg("artifacts.copy"),
    msg("artifacts.download"),
  ]);
  await view.unmount();
});

// SKY-1055: an app is a static bundle. The pane shows its index.html in the html sandbox, with no server and no frame src.
void it("a built app shows its bundle in a srcdoc frame with scripts and no same origin", async () => {
  const realTimeout = globalThis.setTimeout;
  // The build poll waits 2 seconds; the test runs it at once.
  globalThis.setTimeout = ((f: () => void, ms?: number) =>
    realTimeout(f, (ms ?? 0) >= 2000 ? 1 : ms)) as typeof setTimeout;
  const calls: string[] = [];
  const built = {
    state: "built",
    version: 1,
    network: false,
    error_code: null,
    log_tail: null,
    frame_path: "/artifacts/a1/runtime/frame/t/",
    entry_html: '<div id="root"></div><script src="./app.js"></script>',
  };
  respond = (url: string) => {
    if (url.includes("/runtime/open")) {
      calls.push("open");
      return Promise.resolve(
        Response.json({ ...built, state: "building", frame_path: null, entry_html: null }),
      );
    }
    if (url.includes("/runtime/status")) {
      calls.push("status");
      return Promise.resolve(Response.json(built));
    }
    return RESPOND(url);
  };
  try {
    const view = await mount(
      <AppFrame artifactId="a1" content="{}" title="App" onError={() => {}} />,
    );
    await settle((host) => !!host.querySelector("iframe"), view.host);
    const frame = view.host.querySelector("iframe");
    assert.ok(frame, "the pane shows the built bundle");
    assert.deepEqual(calls, ["open", "status"]);
    assert.equal(frame.getAttribute("sandbox"), "allow-scripts");
    assert.equal(frame.getAttribute("src"), null, "the frame loads no page from the API");
    const doc = frame.getAttribute("srcdoc") ?? "";
    assert.ok(doc.includes('<div id="root"></div>'), "the frame holds the bundle's index.html");
    const base = new URL(apiUrl(built.frame_path), window.location.href).href;
    assert.ok(
      doc.includes(`<base href="${base}">`),
      "relative URLs resolve against the bundle's frame route",
    );
    assert.ok(
      doc.includes(`connect-src ${base}`),
      "the page may fetch only the bundle's own files",
    );
    await view.unmount();
  } finally {
    globalThis.setTimeout = realTimeout;
    respond = RESPOND;
  }
});

const { openPaneTab, parsePaneTabs, tabId } = await import("../tabs/registry");
// Each opened tab's row, with its label text and whether it is a preview.
const rows = (host: HTMLElement) =>
  [...host.querySelectorAll<HTMLElement>(OPEN_CHIP)].map((row) => ({
    text: row.firstElementChild?.textContent ?? "",
    preview: row.firstElementChild?.hasAttribute("aria-label") ?? false,
  }));
const currentText = (host: HTMLElement) =>
  host.querySelector('[role="group"] [aria-current="true"]')?.textContent ?? "";
const open = (request: Parameters<typeof openPaneTab>[0]) => act(async () => openPaneTab(request));
const { clickDatasetLink, dataTab } = await import("../tabs/data-tab");
// The real Data body loads the datasets feature, which jsdom cannot run; these tests check tabs only.
dataTab.Body = () => null;
// Data tab refs must be dataset ids; the library read gives each its label.
// Other keys still read as themselves; this one needs its {ref} to show the dataset name.
Object.assign(window, { __APP_MESSAGES__: { "artifacts.data_tab.named": "Data {ref}" } });
// The names cache is shared by the whole module: each test that shows a label
// uses its own dataset ids, so the tests do not depend on their order.
const dataset = (n: number) => `0f8e2c4a9b1d4e6f8a2b3c4d5e6f${n.toString(16).padStart(4, "0")}`;
const DATASETS = [
  { id: dataset(0x11), name: "Alpha" },
  { id: dataset(0x12), name: "Beta" },
  { id: dataset(0x21), name: "Alpha" },
  { id: dataset(0x29), name: "Omega" },
  { id: dataset(0x31), name: "Alpha" },
  { id: dataset(0x42), name: "Beta" },
  { id: dataset(0x51), name: "Alpha" },
  { id: dataset(0x52), name: "Beta" },
];
const respondDatasets = (url: string) =>
  url.endsWith("/datasets/library?include_usage=false")
    ? Promise.resolve(Response.json({ datasets: DATASETS }))
    : RESPOND(url);
const tab = (kind: "setup" | "data", ref: string | null) => ({
  id: tabId(kind, ref),
  kind,
  ref,
  pinned: false,
  preview: false,
});

void it("a new artifact draft comes to the front after the agent opens Setup", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await open({ kind: "setup", ref: null, preview: false });
  assert.equal(currentText(view.host), msg("artifacts.setup_tab"));
  await act(async () =>
    publishArtifactDraft({
      callId: "c-front",
      artifactId: null,
      title: "Fresh",
      kind: "html",
      content: "<p>",
    }),
  );
  assert.match(currentText(view.host), /Fresh/);
  await view.unmount();
});

void it("a closed artifact preview opens again from a card as a normal tab", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await open({ kind: "artifact", ref: "x1", preview: true });
  assert.deepEqual(
    rows(view.host).map((r) => r.preview),
    [true],
  );
  const close = view.host.querySelector<HTMLButtonElement>(
    '[role="group"] > div > button:last-child',
  );
  assert.ok(close);
  await act(async () => close.click());
  assert.equal(rows(view.host).length, 0);
  await act(async () => {
    openArtifact({ id: "x1", title: "X", kind: "markdown" });
  });
  assert.deepEqual(
    rows(view.host).map((r) => r.preview),
    [false],
  );
  // The next agent preview does not close the tab that the card opened.
  await open({ kind: "artifact", ref: "x2", preview: true });
  assert.deepEqual(
    rows(view.host).map((r) => r.preview),
    [false, true],
  );
  await view.unmount();
});

void it("a new Setup or Data preview takes the old preview's place", async () => {
  const D1 = dataset(0x11);
  const D2 = dataset(0x12);
  respond = respondDatasets;
  try {
    const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
    await open({ kind: "data", ref: D1, preview: true });
    await open({ kind: "setup", ref: null, preview: false });
    await open({ kind: "data", ref: D2, preview: true });
    const now = rows(view.host);
    assert.equal(now.length, 2);
    assert.match(now[0]?.text ?? "", /Beta/);
    assert.equal(now[0]?.preview, true);
    assert.equal(now[1]?.text, msg("artifacts.setup_tab"));
    await view.unmount();
  } finally {
    respond = RESPOND;
  }
});

void it("a chat change closes the old chat's tabs, saves nothing before the restore, then merges", async () => {
  const D1 = dataset(0x21);
  const D9 = dataset(0x29);
  respond = respondDatasets;
  try {
    const saves: unknown[] = [];
    const onTabsChange = (tabs: unknown) => saves.push(tabs);
    const savedA = { tabs: [tab("data", D1)], active: tabId("data", D1) };
    const pane = (chatKey: string, saved: typeof savedA | null) => (
      <PaneHost
        changes={<p>{CHANGES_TEXT}</p>}
        chatKey={chatKey}
        saved={saved}
        onTabsChange={onTabsChange}
      />
    );
    const view = await mount(pane("A", null));
    await view.render(pane("A", savedA));
    await flush();
    assert.match(currentText(view.host), /Alpha/);
    assert.equal(saves.length, 0, "a restore sends no save");

    await open({ kind: "setup", ref: null, preview: false });
    await act(async () => {
      openArtifact({ id: "a1", title: "Plan", kind: "markdown" });
    });
    await flush();
    const savedInA = saves.length;
    assert.ok(savedInA > 0);

    await view.render(pane("B", null));
    await flush();
    assert.equal(rows(view.host).length, 0);
    await open({ kind: "data", ref: D9, preview: false });
    await flush();
    assert.equal(saves.length, savedInA, "no save before the new chat's restore");

    const savedB = { tabs: [tab("setup", null)], active: "changes" };
    await view.render(pane("B", savedB));
    await flush();
    assert.match(currentText(view.host), /Omega/);
    assert.equal(saves.length, savedInA + 1);
    assert.deepEqual(saves.at(-1), {
      tabs: [tab("data", D9), tab("setup", null)],
      active: tabId("data", D9),
    });
    await view.unmount();
  } finally {
    respond = RESPOND;
  }
});

void it("a /chat?dataset=<id> link opens its Data tab and leaves the URL", async () => {
  const D1 = dataset(0x31);
  respond = respondDatasets;
  try {
    window.history.replaceState(null, "", `/chat?dataset=${D1}`);
    const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
    await flush();
    assert.match(currentText(view.host), /Alpha/);
    assert.equal(window.location.search, "");
    await view.unmount();
  } finally {
    respond = RESPOND;
  }
});

void it("a /chat?dataset= link with anything but a dataset id opens nothing", async () => {
  window.history.replaceState(null, "", "/chat?dataset=..%2F..%2Fx%3F");
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await flush();
  assert.equal(rows(view.host).length, 0);
  assert.equal(window.location.search, "");
  await view.unmount();
});

void it("a plain click on a dataset link opens the tab in the pane; a modified click goes on", async () => {
  const D2 = dataset(0x42);
  respond = respondDatasets;
  try {
    const click = (keys: { metaKey?: boolean; ctrlKey?: boolean } = {}) => {
      let prevented = false;
      const event = {
        metaKey: false,
        ctrlKey: false,
        shiftKey: false,
        altKey: false,
        button: 0,
        ...keys,
        preventDefault: () => {
          prevented = true;
        },
      } as unknown as React.MouseEvent;
      return { event, prevented: () => prevented };
    };

    const alone = click();
    await act(async () => clickDatasetLink(alone.event, D2));
    assert.equal(alone.prevented(), false, "with no pane the link goes to the chat");

    const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
    for (const keys of [{ metaKey: true }, { ctrlKey: true }]) {
      const modified = click(keys);
      await act(async () => clickDatasetLink(modified.event, D2));
      assert.equal(modified.prevented(), false, "a new-tab click is left alone");
    }
    assert.equal(rows(view.host).length, 0);

    const plain = click();
    await act(async () => clickDatasetLink(plain.event, D2));
    await flush();
    assert.equal(plain.prevented(), true);
    assert.match(currentText(view.host), /Beta/);
    await view.unmount();
  } finally {
    respond = RESPOND;
  }
});

void it("a /chat?dataset= link with no id opens the dataset list and leaves the URL", async () => {
  window.history.replaceState(null, "", "/chat?dataset=");
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await flush();
  assert.equal(currentText(view.host), msg("artifacts.data_tab"));
  assert.equal(window.location.search, "");
  await view.unmount();
});

const closeLabel = (host: HTMLElement) =>
  host.querySelector('[role="group"] > div > button:last-child')?.getAttribute("aria-label");
const dataName = (name: string) =>
  formatMsg("artifacts.data_tab.named", { ref: `\u2068${name}\u2069` });

void it("a Data tab's close button label takes the dataset name when it loads", async () => {
  const messages = (window as unknown as { __APP_MESSAGES__: Record<string, string> })
    .__APP_MESSAGES__;
  messages["artifacts.close_tab"] = "Close {title}";
  const D4 = "4d4d4d4d9b1d4e6f8a2b3c4d5e6f7a84";
  let answer: (res: Response) => void = () => {};
  respond = (url) =>
    url.endsWith("/datasets/library?include_usage=false")
      ? new Promise<Response>((r) => {
          answer = r;
        })
      : RESPOND(url);
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  try {
    await open({ kind: "data", ref: D4, preview: false });
    await flush();
    assert.equal(closeLabel(view.host), `Close ${dataName("4d4d4d4d")}`);
    await act(async () => answer(Response.json({ datasets: [{ id: D4, name: "Gamma" }] })));
    await flush();
    assert.equal(closeLabel(view.host), `Close ${dataName("Gamma")}`);
    // SKY-1157: the name truncates in its own direction; the catalog word stays outside it.
    const label = view.host.querySelector('[role="group"] [aria-current="true"]');
    const named = label?.querySelector('span[dir="auto"]');
    assert.equal(named?.textContent, "\u2068Gamma\u2069");
    assert.equal(named?.textContent?.includes("Data"), false);
    assert.equal(label?.textContent, dataName("Gamma"));
    // In the Hebrew catalog the catalog word comes first, in its own span, outside the name.
    const heNamed =
      (
        JSON.parse(
          readFileSync(new URL("../../../../../i18n/locales/ui/he.json", import.meta.url), "utf8"),
        ) as Record<string, string>
      )["artifacts.data_tab.named"] ?? "";
    assert.match(heNamed, /^\S+ \{ref\}$/);
    messages["artifacts.data_tab.named"] = heNamed;
    await view.render(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
    const parts = Array.from(
      view.host.querySelector('[role="group"] [aria-current="true"]')?.children ?? [],
    ).filter((el) => el.tagName === "SPAN");
    assert.deepEqual(
      parts.map((el) => [el.textContent, el.getAttribute("dir")]),
      [
        [heNamed.split("{ref}")[0], null],
        ["\u2068Gamma\u2069", "auto"],
      ],
    );
  } finally {
    messages["artifacts.data_tab.named"] = "Data {ref}";
    delete messages["artifacts.close_tab"];
    respond = RESPOND;
    await view.unmount();
  }
});

void it("an Artifact tab title takes its own direction only when it has a letter", async () => {
  const { artifactTab } = await import("../tabs/artifact-tab");
  const Label = artifactTab.Label;
  const props = (title: string) => ({ artifact: { title } }) as unknown as TabProps;
  const view = await mount(<Label {...props("Report")} />);
  try {
    assert.equal(view.host.querySelector("span")?.getAttribute("dir"), "auto");
    await view.render(<Label {...props("2026")} />);
    assert.equal(view.host.querySelector("span")?.textContent, "2026");
    assert.equal(view.host.querySelector("span")?.hasAttribute("dir"), false);
  } finally {
    await view.unmount();
  }
});

void it("a deleted dataset's tab shows a short id, and its label reads the library once", async () => {
  const D5 = "5e5e5e5e9b1d4e6f8a2b3c4d5e6f7a85";
  let reads = 0;
  respond = (url) => {
    if (url.endsWith("/datasets/library?include_usage=false")) reads += 1;
    return respondDatasets(url);
  };
  let view: Awaited<ReturnType<typeof mount>> | null = null;
  try {
    for (let i = 0; i < 2; i += 1) {
      view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
      await open({ kind: "data", ref: D5, preview: false });
      await flush();
      assert.equal(currentText(view.host), dataName("5e5e5e5e"));
      assert.notEqual(currentText(view.host), msg("artifacts.data_tab"));
      await view.unmount();
      view = null;
    }
    assert.equal(reads, 1);
  } finally {
    respond = RESPOND;
    await view?.unmount();
  }
});

void it("a dataset asked during a read gets its own read, not a missing mark", async () => {
  const D6 = "6a6a6a6a9b1d4e6f8a2b3c4d5e6f7a86";
  const D7 = "6b6b6b6b9b1d4e6f8a2b3c4d5e6f7a87";
  const answers: Array<(res: Response) => void> = [];
  respond = (url) =>
    url.endsWith("/datasets/library?include_usage=false")
      ? new Promise<Response>((r) => answers.push(r))
      : RESPOND(url);
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  try {
    await open({ kind: "data", ref: D6, preview: false });
    await flush();
    assert.equal(answers.length, 1);
    // D7 is asked while the read for D6 runs; that read's answer cannot know it.
    await open({ kind: "data", ref: D7, preview: false });
    await flush();
    assert.equal(answers.length, 1, "one read at a time");
    await act(async () => answers[0]?.(Response.json({ datasets: [{ id: D6, name: "Six" }] })));
    await flush();
    assert.equal(answers.length, 2, "a second read asks for D7");
    await act(async () =>
      answers[1]?.(
        Response.json({
          datasets: [
            { id: D6, name: "Six" },
            { id: D7, name: "Seven" },
          ],
        }),
      ),
    );
    await flush();
    assert.deepEqual(
      rows(view.host).map((r) => r.text),
      [dataName("Six"), dataName("Seven")],
    );
  } finally {
    respond = RESPOND;
    await view.unmount();
  }
});

// Click the close button of the opened tab at `index`.
const closeRow = (host: HTMLElement, index: number) =>
  act(async () =>
    host
      .querySelectorAll<HTMLButtonElement>('[role="group"] > div > button:last-child')
      [index]?.click(),
  );

void it("closing the artifact under a Setup selection keeps Setup on screen", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => {
    openArtifact({ id: "a1", title: "Plan", kind: "markdown" });
  });
  await open({ kind: "setup", ref: null, preview: false });
  assert.equal(currentText(view.host), msg("artifacts.setup_tab"));
  await closeRow(view.host, 0);
  await flush();
  assert.equal(rows(view.host).length, 1);
  assert.equal(currentText(view.host), msg("artifacts.setup_tab"));
  await view.unmount();
});

void it("closing the shown artifact selects its Setup neighbor", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await open({ kind: "setup", ref: null, preview: false });
  await act(async () => {
    openArtifact({ id: "a1", title: "Plan", kind: "markdown" });
  });
  assert.match(currentText(view.host), /Plan/);
  await closeRow(view.host, 1);
  await flush();
  assert.equal(currentText(view.host), msg("artifacts.setup_tab"));
  await view.unmount();
});

void it("a new artifact preview takes the old preview's place in the row", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await open({ kind: "artifact", ref: "x1", preview: true });
  await open({ kind: "setup", ref: null, preview: false });
  await open({ kind: "artifact", ref: "x2", preview: true });
  await flush();
  assert.deepEqual(
    rows(view.host).map((r) => r.preview),
    [true, false],
  );
  await view.unmount();
});

void it("a card click on an artifact preview keeps it; an agent save does not", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await open({ kind: "artifact", ref: "x1", preview: true });
  await act(async () => {
    openArtifact({ id: "x1", title: "X", kind: "markdown", callId: "c-save" });
  });
  assert.deepEqual(
    rows(view.host).map((r) => r.preview),
    [true],
  );
  await act(async () => {
    openArtifact({ id: "x1", title: "X", kind: "markdown" });
  });
  assert.deepEqual(
    rows(view.host).map((r) => r.preview),
    [false],
  );
  await view.unmount();
});

void it("a blank chat that becomes a chat keeps its tabs and saves them at once", async () => {
  const D1 = dataset(0x51);
  const D2 = dataset(0x52);
  respond = respondDatasets;
  try {
    const saves: unknown[] = [];
    let taken = 0;
    const pane = (chatKey: string | null, adopted: string | null, saved: unknown) => (
      <PaneHost
        changes={<p>{CHANGES_TEXT}</p>}
        chatKey={chatKey}
        adoptedChatKey={adopted}
        onAdopted={() => taken++}
        saved={saved as never}
        onTabsChange={(tabs) => saves.push(tabs)}
      />
    );
    const view = await mount(pane(null, null, null));
    await open({ kind: "data", ref: D1, preview: false });
    await view.render(pane("N", "N", { tabs: [], active: null }));
    await flush();
    assert.equal(rows(view.host).length, 1);
    assert.deepEqual(saves.at(-1), { tabs: [tab("data", D1)], active: tabId("data", D1) });
    assert.equal(taken, 1, "the pane takes the adoption, so it applies once");

    // A pick of another chat from a blank chat still closes the blank chat's tabs.
    await view.render(pane(null, null, null));
    await open({ kind: "data", ref: D2, preview: false });
    await view.render(pane("N", null, null));
    await flush();
    assert.equal(rows(view.host).length, 0);
    await view.unmount();
  } finally {
    respond = RESPOND;
  }
});

void it("a chat change does not hide a writing draft on the return", async () => {
  const pane = (chatKey: string) => <PaneHost changes={<p>{CHANGES_TEXT}</p>} chatKey={chatKey} />;
  const view = await mount(pane("A"));
  const draft = (content: string) =>
    act(async () =>
      publishArtifactDraft({
        callId: "c-w",
        artifactId: null,
        title: "Draft",
        kind: "html",
        content,
      }),
    );
  await draft("<p>");
  assert.equal(rows(view.host).length, 1);
  await view.render(pane("B"));
  await view.render(pane("A"));
  await draft("<p>more");
  assert.equal(rows(view.host).length, 1);
  await view.unmount();
});

void it("two chats with no saved tabs both save after a return", async () => {
  const saves: unknown[] = [];
  // One object for both chats, as an empty save once parsed to.
  const empty = { tabs: [], active: null };
  const pane = (chatKey: string) => (
    <PaneHost
      changes={<p>{CHANGES_TEXT}</p>}
      chatKey={chatKey}
      saved={empty}
      onTabsChange={(tabs) => saves.push(tabs)}
    />
  );
  const view = await mount(pane("A"));
  await view.render(pane("B"));
  await view.render(pane("A"));
  await flush();
  await open({ kind: "data", ref: "d1", preview: false });
  await flush();
  assert.deepEqual(saves.at(-1), { tabs: [tab("data", "d1")], active: tabId("data", "d1") });
  await view.unmount();
});

void it("a switch from Tasks to a chat whose saved selection is Setup shows Setup", async () => {
  const saves: unknown[] = [];
  const savedB = { tabs: [tab("setup", null)], active: "setup" };
  const pane = (chatKey: string, saved: PaneTabs) => (
    <PaneHost
      changes={<p>{CHANGES_TEXT}</p>}
      chatKey={chatKey}
      saved={saved}
      onTabsChange={(tabs) => saves.push(tabs)}
    />
  );
  const view = await mount(pane("A", { tabs: [], active: null }));
  await flush();
  await open({ kind: "tasks", ref: null, preview: false });
  await flush();
  saves.length = 0;
  await view.render(pane("B", savedB));
  await flush();
  await flush();
  assert.equal(currentText(view.host), msg("artifacts.setup_tab"));
  assert.deepEqual(saves, []);
  await view.unmount();
});

void it("two previews opened in the same tick leave one preview", async () => {
  const saves: Array<{ tabs: Array<{ ref: string | null }>; active: string | null }> = [];
  const view = await mount(
    <PaneHost
      changes={<p>{CHANGES_TEXT}</p>}
      chatKey="A"
      saved={{ tabs: [], active: null }}
      onTabsChange={(tabs) => saves.push(tabs as (typeof saves)[number])}
    />,
  );
  await flush();
  await act(async () => {
    openPaneTab({ kind: "artifact", ref: "x1", preview: true });
    openPaneTab({ kind: "data", ref: "d1", preview: true });
  });
  await flush();
  assert.deepEqual(
    rows(view.host).map((r) => r.preview),
    [true],
  );
  assert.deepEqual(
    saves.at(-1)?.tabs.map((t) => t.ref),
    ["d1"],
  );

  await act(async () => {
    openPaneTab({ kind: "artifact", ref: "x2", preview: true });
    openPaneTab({ kind: "artifact", ref: "x3", preview: true });
  });
  await flush();
  assert.deepEqual(
    rows(view.host).map((r) => r.preview),
    [true],
  );
  assert.deepEqual(
    saves.at(-1)?.tabs.map((t) => t.ref),
    ["x3"],
  );
  await view.unmount();
});

void it("Enter on a preview tab keeps it", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await open({ kind: "data", ref: "d1", preview: true });
  const button = view.host.querySelector<HTMLButtonElement>('[role="group"] > div > button');
  assert.ok(button);
  await act(async () => {
    button.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  assert.deepEqual(
    rows(view.host).map((r) => r.preview),
    [false],
  );
  await view.unmount();
});

void it("a save keeps the saved tabs of a kind that this client does not know", async () => {
  const saves: unknown[] = [];
  const future = { id: "board:b1", kind: "board", ref: "b1", pinned: false, preview: false };
  const saved = { tabs: [], active: null, unknown: [future] };
  const view = await mount(
    <PaneHost
      changes={<p>{CHANGES_TEXT}</p>}
      chatKey="A"
      saved={saved}
      onTabsChange={(tabs) => saves.push(tabs)}
    />,
  );
  await flush();
  await open({ kind: "setup", ref: null, preview: false });
  await flush();
  assert.deepEqual(saves.at(-1), { tabs: [tab("setup", null), future], active: "setup" });
  await view.unmount();
});

void it("a long app build shows one progress line in place of its caption", async () => {
  respond = (url: string) =>
    url.includes("/runtime/")
      ? Promise.resolve(
          Response.json({
            state: "building",
            version: 1,
            network: false,
            error_code: null,
            log_tail: null,
            frame_path: null,
            entry_html: null,
          }),
        )
      : RESPOND(url);
  let now = performance.now();
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
  const view = await mount(<AppFrame artifactId="a1" content='{"long":1}' title="App" onError={() => {}} />);
  try {
    await settle(building, view.host);
    assert.ok(!view.host.querySelector('[role="progressbar"]'));
    now += 6000;
    await act(async () => mock.timers.tick(6000));
    assert.equal(view.host.querySelectorAll('[role="progressbar"]').length, 1);
    assert.equal(view.host.querySelectorAll('[role="status"]').length, 1);
  } finally {
    mock.timers.reset();
    mock.restoreAll();
    await view.unmount();
    respond = RESPOND;
  }
});

/** Replace the wait clocks; `pass` moves them and lets the wait lines tick. */
function waitClock() {
  let now = performance.now();
  let date = Date.now();
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
  mock.method(Date, "now", () => date);
  return {
    pass: async (ms: number) => {
      now += ms;
      date += ms;
      await act(async () => mock.timers.tick(ms));
    },
    restore: () => {
      mock.timers.reset();
      mock.restoreAll();
    },
  };
}

const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
/** Drop the times that the tests before taught. */
function forgetWaits() {
  dom.window.localStorage.clear();
  resetLayoutHintsForTests();
}

void it("a failed edit of a saved artifact teaches no write time", async () => {
  forgetWaits();
  const clock = waitClock();
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  try {
    await act(async () => openArtifact({ id: "a1", title: "One", kind: "markdown" }));
    const draft = { callId: "c-bad", artifactId: "a1", title: "", kind: null, content: null };
    await act(async () => publishArtifactDraft(draft));
    await clock.pass(5000);
    await act(async () =>
      endArtifactDraft({ callId: "c-bad", artifactId: "a1", failed: true }),
    );
    assert.equal(expectedWait("artifact-write"), null);
  } finally {
    clock.restore();
    await view.unmount();
  }
});

void it("a write that the user comes back to keeps its true start", async () => {
  forgetWaits();
  const clock = waitClock();
  const draft = { callId: "c-long", artifactId: null, title: "Plan", kind: null, content: null };
  const first = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await act(async () => publishArtifactDraft(draft));
  await clock.pass(60_000);
  await act(async () => endArtifactDraft({ callId: "c-long", artifactId: null, failed: false }));
  await first.unmount();
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  try {
    await act(async () => publishArtifactDraft(draft));
    await clock.pass(3000);
    await act(async () =>
      openArtifact({ id: "a1", title: "Plan", kind: "markdown", callId: "c-long" }),
    );
    assert.equal(Math.round((expectedWait("artifact-write") ?? 0) / 1000), 63);
  } finally {
    clock.restore();
    await view.unmount();
  }
});

void it("a pane that joins a running build shows its progress after 5 seen seconds and teaches nothing", async () => {
  forgetWaits();
  const realTimeout = globalThis.setTimeout;
  globalThis.setTimeout = ((f: () => void, ms?: number) =>
    realTimeout(f, (ms ?? 0) >= 2000 ? 1 : ms)) as typeof setTimeout;
  let built = false;
  respond = (url: string) =>
    url.includes("/runtime/")
      ? Promise.resolve(
          Response.json({
            state: built ? "built" : "building",
            version: 1,
            network: false,
            error_code: null,
            log_tail: null,
            frame_path: built ? "/artifacts/a1/runtime/frame/t/" : null,
            entry_html: built ? "<p>app</p>" : null,
          }),
        )
      : RESPOND(url);
  const clock = waitClock();
  const app = <AppFrame artifactId="a1" content='{"join":1}' title="App" onError={() => {}} />;
  const first = await mount(app);
  await settle(building, first.host);
  await clock.pass(60_000);
  await first.unmount();
  const view = await mount(app);
  try {
    await settle(building, view.host);
    await clock.pass(500);
    assert.ok(!view.host.querySelector('[role="progressbar"]'), "the user just came to it");
    await clock.pass(5000);
    assert.ok(view.host.querySelector('[role="progressbar"]'));
    built = true;
    await settle((host) => !!host.querySelector("iframe"), view.host);
    assert.ok(view.host.querySelector("iframe"));
    assert.equal(expectedWait("artifact-build"), null);
  } finally {
    clock.restore();
    await view.unmount();
    globalThis.setTimeout = realTimeout;
    respond = RESPOND;
  }
});

/** Press Chrome's key for the last closed tab; tells whether the pane took it. */
const pressReopen = async () => {
  const event = new window.KeyboardEvent("keydown", {
    key: "T",
    shiftKey: true,
    ...(/Mac/.test(navigator.platform) ? { metaKey: true } : { ctrlKey: true }),
    bubbles: true,
    cancelable: true,
  });
  await act(async () => void document.body.dispatchEvent(event));
  return event.defaultPrevented;
};
const closeFront = (host: HTMLElement) =>
  act(async () =>
    host
      .querySelector('[role="group"] [aria-current="true"]')!
      .closest("[data-chip]")!
      .querySelector<HTMLButtonElement>(":scope button:last-child")!
      .click(),
  );

void it("the desktop app opens closed tabs again, the last one first, and never a terminal", async () => {
  Object.assign(window, { skynetDesktop: {} });
  const env = (window as unknown as { __APP_ENV__?: unknown }).__APP_ENV__;
  Object.assign(window, { __APP_ENV__: { ...(env as object), localMode: true } });
  try {
    let shown = 0;
    const view = await mount(
      <PaneHost changes={<p>{CHANGES_TEXT}</p>} onOpen={() => void (shown += 1)} />,
    );
    await open({ kind: "changes", ref: null, preview: false });
    await open({ kind: "setup", ref: null, preview: false });
    await open({ kind: "subagents", ref: null, preview: false });
    await open({ kind: "terminal", ref: null, preview: false });
    const all = rows(view.host).map((r) => r.text);
    assert.equal(all.length, 4);
    await closeFront(view.host);
    await closeFront(view.host);
    await closeFront(view.host);
    assert.equal(rows(view.host).length, 1);
    shown = 0;

    assert.equal(await pressReopen(), true);
    assert.equal(currentText(view.host), msg("artifacts.setup_tab"));
    await pressReopen();
    assert.deepEqual(
      rows(view.host).map((r) => r.text),
      [all[0], all[1], all[2]],
    );
    assert.equal(shown, 2);
    await pressReopen();
    assert.equal(rows(view.host).length, 3, "the closed terminal stays closed");
    await view.unmount();
  } finally {
    Object.assign(window, { __APP_ENV__: env });
    delete (window as { skynetDesktop?: unknown }).skynetDesktop;
  }
});

void it("a browser keeps its own key for a closed tab", async () => {
  const view = await mount(<PaneHost changes={<p>{CHANGES_TEXT}</p>} />);
  await open({ kind: "setup", ref: null, preview: false });
  await open({ kind: "subagents", ref: null, preview: false });
  await closeFront(view.host);
  assert.equal(await pressReopen(), false);
  assert.equal(rows(view.host).length, 1);
  await view.unmount();
});

void it("the engine's key for the file picker opens it, and does nothing without a rule", async () => {
  const { setKeyRules } = await import("@/shared/lib/key-rules");
  const { isMac } = await import("@/shared/hooks/use-is-mac");
  let picker = false;
  const view = await mount(
    <PaneHost
      changes={<p>{CHANGES_TEXT}</p>}
      renderPicker={({ open }) => {
        picker = open;
        return null;
      }}
    />,
  );
  const press = async () => {
    const event = new window.KeyboardEvent("keydown", {
      key: "p",
      ...(isMac() ? { metaKey: true } : { ctrlKey: true }),
      bubbles: true,
      cancelable: true,
    });
    await act(async () => void document.body.dispatchEvent(event));
    return event.defaultPrevented;
  };
  try {
    assert.equal(await press(), false);
    assert.equal(picker, false);
    setKeyRules([{ command: "filePicker.toggle", key: "mod+p" }]);
    assert.equal(await press(), true);
    assert.equal(picker, true);
  } finally {
    setKeyRules(null);
    await view.unmount();
  }
});

void it("the desktop app has a fixed key for the file picker, and the user's rules replace it", async () => {
  const { setKeyRules } = await import("@/shared/lib/key-rules");
  const { isMac } = await import("@/shared/hooks/use-is-mac");
  let picker = false;
  const view = await mount(
    <PaneHost
      changes={<p>{CHANGES_TEXT}</p>}
      renderPicker={({ open }) => {
        picker = open;
        return null;
      }}
    />,
  );
  const terminal = document.body.appendChild(document.createElement("div"));
  terminal.className = "xterm";
  const press = async (target: Element = document.body) => {
    const event = new window.KeyboardEvent("keydown", {
      key: "p",
      code: "KeyP",
      ...(isMac() ? { metaKey: true } : { ctrlKey: true }),
      bubbles: true,
      cancelable: true,
    });
    await act(async () => void target.dispatchEvent(event));
    return event.defaultPrevented;
  };
  Object.assign(window, { skynetDesktop: {} });
  try {
    setKeyRules([]);
    assert.equal(await press(), false, "the user took the key away");
    setKeyRules(null);
    assert.equal(await press(terminal), false, "the terminal keeps its key");
    assert.equal(picker, false);
    assert.equal(await press(), true);
    assert.equal(picker, true);
  } finally {
    setKeyRules(null);
    terminal.remove();
    Reflect.deleteProperty(window, "skynetDesktop");
    await view.unmount();
  }
});

void it("the user's key shows the changes and hides them again", async () => {
  const { setKeyRules } = await import("@/shared/lib/key-rules");
  const said: string[] = [];
  const view = await mount(
    <PaneHost
      changes={<p>{CHANGES_TEXT}</p>}
      onOpen={() => said.push("open")}
      onEmpty={() => said.push("hide")}
    />,
  );
  const press = async (init: KeyboardEventInit = {}) => {
    const event = new window.KeyboardEvent("keydown", {
      key: "d",
      code: "KeyD",
      altKey: true,
      bubbles: true,
      cancelable: true,
      ...init,
    });
    await act(async () => void document.body.dispatchEvent(event));
    return event.defaultPrevented;
  };
  try {
    await open({ kind: "setup", ref: null, preview: false });
    said.length = 0;
    assert.equal(await press(), false, "no rule, no key");
    setKeyRules([
      { command: "diff.toggle", key: "alt+d" },
      { command: "preview.toggle", key: "alt+b" },
    ]);
    assert.equal(await press(), true);
    assert.equal(view.host.querySelector('[aria-current="true"]')?.textContent, "artifacts.files_tab");
    assert.equal(said.at(-1), "open");
    await press();
    assert.equal(said.at(-1), "hide");
    assert.equal(await press({ key: "b", code: "KeyB" }), false, "a hosted chat has no browser");
  } finally {
    setKeyRules(null);
    await view.unmount();
  }
});
