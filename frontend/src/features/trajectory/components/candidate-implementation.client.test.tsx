/*
 * Mounts a candidate's replay in jsdom (SKY-1022).
 * candidate-implementation.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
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
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  // The drawer's tabs schedule a frame on mount.
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
});
// The icon library's styles read matchMedia at import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
});
// jsdom has no ResizeObserver; the step list only measures with it.
class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
Object.assign(dom.window, { matchMedia, ResizeObserver });
Object.assign(globalThis, { matchMedia, ResizeObserver });
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");

registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const stepLoads: string[] = [];
// Each test sets the page that a step load gets. A test can hold a load open.
let respond: (url: URL) => Promise<unknown> = async () => page([], false);
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = String(input);
  if (url.includes("/steps")) stepLoads.push(url);
  const body = await respond(new URL(url, "https://example.test/"));
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
}) as typeof fetch;

function page(steps: unknown[], hasMore: boolean) {
  return { agents: [{ agent_id: "loop", step_count: steps.length }], agent_id: "loop", steps, has_more: hasMore, next_after_seq: steps.length };
}

const T0 = Date.parse("2026-01-01T00:00:00Z");

/** A command step that ends `seq` minutes after T0. */
function command(seq: number) {
  return {
    step_id: `s${seq}`,
    seq,
    kind: "command",
    tree_id: null,
    created_at: new Date(T0 + seq * 60_000).toISOString().replace(".000Z", "Z"),
    command: `echo ${seq}`,
    output: "",
    response: null,
    call: null,
    exit_code: 0,
    truncated: false,
  };
}

const { createRoot } = await import("react-dom/client");
const { CandidateImplementation, useCandidateReplay } = await import("./CandidateImplementation");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { TrajectoryDrawer } = await import("./TrajectoryDrawer");
const { ReplayStepDetail } = await import("./ReplayStepDetail");

after(() => dom.window.close());

type Window = { label: string; after: string | null; until: string; treeId: string | null; lane: string | null };
const WINDOW: Window = { label: "3", after: "2026-01-01T00:00:00Z", until: "2026-01-01T00:10:00Z", treeId: null, lane: null };

// The drawer's wiring: it loads the replay and reports `shows`, the flag that hides the files.
let lastShows: boolean | null = null;
// Every `pending` value the drawer saw, in render order, so a test can see a width jump.
const pendingSeen: boolean[] = [];
function Replay({ window }: { window: Window | null }) {
  const replay = useCandidateReplay("run-1", undefined, window);
  lastShows = replay.shows;
  pendingSeen.push(replay.pending);
  return (
    <TooltipProvider>
      <CandidateImplementation optimizationId="run-1" replay={replay} />
    </TooltipProvider>
  );
}

async function mount(window: Window | null = { ...WINDOW }) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<Replay window={window} />));
  return { container, root };
}

/** Wait until the load stops asking for pages. */
async function settle() {
  for (let i = 0; i < 100; i++) {
    const before = stepLoads.length;
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 5)));
    if (stepLoads.length === before) return;
  }
}

void test("a new window with the same values does not load the steps again", async () => {
  stepLoads.length = 0;
  respond = async () => page([], false);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const show = (window: Window) => React.act(async () => root.render(<Replay window={window} />));

  await show({ ...WINDOW });
  assert.equal(stepLoads.length, 1, stepLoads.join("\n"));
  await show({ ...WINDOW });
  assert.equal(stepLoads.length, 1, stepLoads.join("\n"));
  await show({ ...WINDOW, until: "2026-01-01T00:20:00Z" });
  assert.equal(stepLoads.length, 2, stepLoads.join("\n"));

  await React.act(async () => root.unmount());
  container.remove();
});

void test("the step counter fills in its numbers", async () => {
  respond = async () => page([command(1), command(2)], false);
  const { container, root } = await mount();
  const text = container.textContent ?? "";
  assert.match(text, /Step 2 of 2/);
  assert.doesNotMatch(text, /[{}]/);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("an unmount stops the load before the next page", async () => {
  stepLoads.length = 0;
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  respond = async () => {
    await held;
    return page([command(1)], true);
  };
  const { container, root } = await mount();
  assert.equal(stepLoads.length, 1);
  await React.act(async () => root.unmount());
  release();
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.equal(stepLoads.length, 1, stepLoads.join("\n"));
  container.remove();
});

void test("a long load shows how many steps it has, and the count goes away at the end", async (t) => {
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  respond = async (url) => {
    if (url.searchParams.get("after_seq") === "-1") return page([command(1), command(2)], true);
    await held;
    return page([command(3)], false);
  };
  const { container, root } = await mount();
  const bar = () => container.querySelector('[role="progressbar"]');
  // The progress line starts after five seconds.
  const realNow = performance.now.bind(performance);
  t.mock.method(performance, "now", () => realNow() + 6000);
  await React.act(async () => new Promise((resolve) => setTimeout(resolve, 600)));
  assert.match(bar()?.getAttribute("aria-label") ?? "", /\b2\b/);
  assert.equal(bar()?.closest('[aria-hidden="true"], [role="log"]'), null);
  release();
  await settle();
  assert.equal(bar(), null);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a late candidate in a long run loads only its own window", async () => {
  stepLoads.length = 0;
  const all = Array.from({ length: 3000 }, (_, seq) => command(seq));
  // The mock server honors since and after_seq the way the steps route does.
  respond = async (url) => {
    let afterSeq = Number(url.searchParams.get("after_seq"));
    const since = url.searchParams.get("since");
    if (since !== null) {
      const earlier = all.filter((step) => step.seq > afterSeq && Date.parse(step.created_at) <= Date.parse(since));
      if (earlier.length > 0) afterSeq = earlier.slice(-20)[0]!.seq - 1;
    }
    const limit = Number(url.searchParams.get("limit"));
    const rest = all.filter((step) => step.seq > afterSeq);
    const steps = rest.slice(0, limit);
    return { ...page(steps, rest.length > limit), next_after_seq: steps.at(-1)?.seq ?? afterSeq };
  };
  const at = (seq: number) => new Date(T0 + seq * 60_000).toISOString();
  const { container, root } = await mount({ ...WINDOW, after: at(2500), until: at(2503) });
  await settle();
  const text = container.textContent ?? "";
  assert.match(text, /echo 2501/);
  assert.match(text, /echo 2503/);
  assert.doesNotMatch(text, /echo 2499\b/);
  assert.doesNotMatch(text, /too long|too_long/i);
  assert.ok(stepLoads.length <= 3, stepLoads.join("\n"));
  assert.match(stepLoads[0]!, /since=/);
  assert.equal(lastShows, true);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a replay with no agent for the lane does not hide the files", async () => {
  stepLoads.length = 0;
  respond = async () => page([command(1), command(2)], false);
  const { container, root } = await mount({ ...WINDOW, lane: "gepa" });
  await settle();
  assert.equal(lastShows, false);
  assert.equal(stepLoads.length, 1, stepLoads.join("\n"));
  await React.act(async () => root.unmount());
  container.remove();
});

void test("no window loads nothing and hides no files", async () => {
  stepLoads.length = 0;
  const { container, root } = await mount(null);
  await settle();
  assert.equal(stepLoads.length, 0);
  assert.equal(lastShows, false);
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a replay is pending from its first render until its load ends", async () => {
  stepLoads.length = 0;
  pendingSeen.length = 0;
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  respond = async () => {
    await held;
    return page([], false);
  };
  const { container, root } = await mount();
  // The drawer opens narrow, so the first render already counts the replay as pending.
  assert.equal(pendingSeen[0], true);
  assert.ok(pendingSeen.every(Boolean));
  release();
  await settle();
  assert.equal(pendingSeen.at(-1), false);
  // An empty replay ends with nothing to show, so the drawer opens the file browser wide.
  assert.equal(lastShows, false);
  await React.act(async () => root.unmount());
  container.remove();
});

const NODE = {
  candidate_id: "c1",
  parent_id: null,
  parents_extra: [],
  generation: 0,
  score: 0.5,
  per_example: [],
  prompt: { "main.py": "print(1)" },
  discovered_at_evals: 1,
  iteration: 1,
  timestamp: "2026-01-01T00:10:00Z",
  children: [],
  x: 0,
  y: 0,
  subtreeWidth: 1,
  isWinner: true,
  isSeed: false,
  isOnSpine: true,
};
const GHOST = {
  rejection_id: "r1",
  iteration: 2,
  parent_id: "c1",
  parent_score: 0.5,
  proposal_score: 0.4,
  subsample_size: 0,
  proposal_prompt: { "main.py": "print(2)" },
  parent_prompt: { "main.py": "print(1)" },
  subsample_ids: [],
  per_example_parent: [],
  per_example_proposal: [],
  x: 0,
  y: 0,
};
type Selection = React.ComponentProps<typeof TrajectoryDrawer>["selection"];

/** Render the drawer as the owner of a repository run sees it. */
function Drawer({
  open,
  selection,
  renderRepoVersion = () => null,
}: {
  open: boolean;
  selection: Selection;
  renderRepoVersion?: () => null;
}) {
  return (
    <TooltipProvider>
      <TrajectoryDrawer
        scoreDecimals={2}
        open={open}
        onOpenChange={() => {}}
        selection={selection}
        minibatch={[]}
        blackbox={{ hasCases: false, rendersByText: new Map(), isRepository: true, renderRepoVersion }}
        implementation={{ optimizationId: "run-1", windowFor: () => ({ ...WINDOW }) }}
      />
    </TooltipProvider>
  );
}

/** The width that the open drawer sets on its panel. */
function drawerWidth(): string {
  const panel = document.querySelector<HTMLElement>("[style*='--drawer-w']");
  return panel?.style.getPropertyValue("--drawer-w") ?? "";
}

void test("a closed drawer loads no steps, and opening it loads them", async () => {
  stepLoads.length = 0;
  respond = async () => page([command(1)], false);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const selection: Selection = { kind: "candidate", node: NODE, parent: null };
  await React.act(async () => root.render(<Drawer open={false} selection={selection} />));
  await settle();
  assert.equal(stepLoads.length, 0, stepLoads.join("\n"));
  await React.act(async () => root.render(<Drawer open selection={selection} />));
  await settle();
  assert.equal(stepLoads.length, 1, stepLoads.join("\n"));
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a closing drawer keeps its replay layout and loads no more steps", async () => {
  stepLoads.length = 0;
  respond = async () => page([command(1), command(2)], false);
  // jsdom runs no CSS animations, so the sheet would unmount at once. Give its
  // content a slide-out, so the closed drawer stays mounted as it does in a browser.
  const realStyle = globalThis.getComputedStyle;
  const slidingStyle = (element: Element) => {
    const style = realStyle(element);
    return new Proxy(style, {
      get: (target, key) => {
        if (key === "animationName") return element.getAttribute("data-state") === "closed" ? "slide-out" : "slide-in";
        const value = Reflect.get(target, key, target) as unknown;
        return typeof value === "function" ? value.bind(target) : value;
      },
    });
  };
  Object.assign(globalThis, { getComputedStyle: slidingStyle });
  const calls: number[] = [];
  const renderRepoVersion = () => {
    calls.push(1);
    return null;
  };
  const tabs = () => Array.from(document.querySelectorAll("[role='tab']"), (tab) => tab.textContent);
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const selection: Selection = { kind: "candidate", node: NODE, parent: null };
  try {
    await React.act(async () =>
      root.render(<Drawer open selection={selection} renderRepoVersion={renderRepoVersion} />),
    );
    await settle();
    assert.equal(stepLoads.length, 1, stepLoads.join("\n"));
    const open = tabs();
    assert.equal(open.length, 2, open.join(", "));
    // The files show while the replay loads (they stay if it ends empty), so count only the close.
    calls.length = 0;
    await React.act(async () =>
      root.render(<Drawer open={false} selection={selection} renderRepoVersion={renderRepoVersion} />),
    );
    await settle();
    assert.ok(document.querySelector("[data-state='closed'][role='dialog']"), "the sheet unmounted before its slide-out");
    assert.deepEqual(tabs(), open);
    assert.equal(calls.length, 0);
    assert.equal(stepLoads.length, 1, stepLoads.join("\n"));
  } finally {
    Object.assign(globalThis, { getComputedStyle: realStyle });
    await React.act(async () => root.unmount());
    container.remove();
  }
});

void test("the owner's drawer opens narrow for a scored version and wide for a rejected one", async () => {
  stepLoads.length = 0;
  const savedWidth = Object.getOwnPropertyDescriptor(window, "innerWidth");
  const savedStorage = { ...window.localStorage };
  window.localStorage.clear();
  // jsdom's window is 1024px wide, and the drawer caps its width below the window.
  Object.defineProperty(window, "innerWidth", { configurable: true, value: 1920 });
  const held = new Promise<never>(() => {});
  respond = () => held;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () => root.render(<Drawer open selection={{ kind: "candidate", node: NODE, parent: null }} />));
    assert.equal(drawerWidth(), "520px");
    await React.act(async () => root.render(<Drawer open selection={{ kind: "rejected", ghost: GHOST, parent: NODE }} />));
    await settle();
    assert.equal(drawerWidth(), "1080px");
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
    if (savedWidth) Object.defineProperty(window, "innerWidth", savedWidth);
    window.localStorage.clear();
    for (const [key, value] of Object.entries(savedStorage)) window.localStorage.setItem(key, value);
  }
});

void test("the files of a step are its own after a late answer and after a cached pair", async () => {
  const answers = new Map<string, () => void>();
  respond = (url) =>
    new Promise((resolve) => {
      const head = url.searchParams.get("head") ?? "";
      const files = [
        { path: `${head}.txt`, status: "added", binary: true, before: null, after: null },
      ];
      answers.set(head, () => resolve({ files, files_omitted: 0, partial: false }));
    });
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const cache = new Map();
  const show = (head: string) =>
    React.act(async () =>
      root.render(
        <TooltipProvider>
          <ReplayStepDetail
            step={{ ...command(1), tree_id: head } as never}
            base="base"
            optimizationId="run-1"
            diffCache={cache}
          />
        </TooltipProvider>,
      ),
    );
  const answer = (head: string) =>
    React.act(async () => {
      answers.get(head)?.();
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
  const paths = () => [...container.querySelectorAll("code")].map((el) => el.textContent);
  try {
    await show("one");
    await show("two");
    await answer("two");
    assert.ok(paths().includes("two.txt"));
    await answer("one");
    assert.ok(paths().includes("two.txt"), "the late answer of the old step replaces nothing");
    await show("one");
    assert.ok(paths().includes("one.txt"), "a cached pair shows with no load");
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
    respond = async () => page([], false);
  }
});
