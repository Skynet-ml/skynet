import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>");
Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  IS_REACT_ACT_ENVIRONMENT: true,
});
const React = await import("react");
const { createRoot } = await import("react-dom/client");
const { forgetResource, prefetchResource, setResource, useCachedResource, useResourceAccount } = await import(
  "./use-cached-resource.ts"
);

const KEY = "test";
let reads: Array<PromiseWithResolvers<string>> = [];
const fetcher = () => {
  const read = Promise.withResolvers<string>();
  reads.push(read);
  return read.promise;
};
const answer = (index: number, value: string) =>
  React.act(async () => reads[index]!.resolve(value));
const refuse = (index: number) => React.act(async () => reads[index]!.reject(new Error("down")));

async function mount() {
  const shown = {} as { current: ReturnType<typeof useCachedResource<string>> };
  function Probe() {
    shown.current = useCachedResource(KEY, fetcher);
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await React.act(async () => root.render(React.createElement(Probe)));
  return { shown, unmount: () => React.act(async () => root.unmount()) };
}

afterEach(() => {
  forgetResource(KEY);
  reads = [];
});

test("shares one read between a prefetch and every tab, and gives each the answer", async () => {
  void prefetchResource(KEY, fetcher);
  const [one, two] = [await mount(), await mount()];
  assert.equal(reads.length, 1);
  assert.equal(one.shown.current.data, undefined);
  await answer(0, "a");
  assert.equal(one.shown.current.data, "a");
  assert.equal(two.shown.current.data, "a");
  await one.unmount();
  await two.unmount();
  // A tab that opens again shows the kept answer at once and reads in the background.
  const again = await mount();
  assert.equal(again.shown.current.data, "a");
  assert.equal(reads.length, 2);
  await again.unmount();
});

test("the newest read wins, also when an older one answers or fails last", async () => {
  const { shown, unmount } = await mount();
  await React.act(async () => shown.current.reload());
  await React.act(async () => shown.current.reload());
  await answer(2, "new");
  await answer(0, "old");
  await refuse(1);
  assert.equal(shown.current.data, "new");
  assert.equal(shown.current.failed, false);
  await unmount();
});

test("a value the caller sets shows at once, and a read that still runs cannot replace it", async () => {
  const { shown, unmount } = await mount();
  await React.act(async () => setResource(KEY, "set"));
  assert.equal(shown.current.data, "set");
  await answer(0, "old");
  assert.equal(shown.current.data, "set");
  assert.equal(reads.length, 1);
  await unmount();
});

test("forget drops the answer and a read that still runs", async () => {
  const running = prefetchResource(KEY, fetcher);
  forgetResource(KEY);
  reads[0]!.resolve("old");
  await running;
  const { shown, unmount } = await mount();
  assert.equal(shown.current.data, undefined);
  assert.equal(reads.length, 2);
  await answer(1, "new");
  assert.equal(shown.current.data, "new");
  await unmount();
});

test("a first read that fails says so, and a retry clears it", async () => {
  const { shown, unmount } = await mount();
  await refuse(0);
  assert.equal(shown.current.failed, true);
  await React.act(async () => shown.current.reload());
  await answer(1, "a");
  assert.deepEqual([shown.current.data, shown.current.failed], ["a", false]);
  await unmount();
});

test("a read after a change that fails says so; a background read that fails does not", async () => {
  setResource(KEY, "kept");
  const { shown, unmount } = await mount();
  await refuse(0);
  assert.deepEqual([shown.current.data, shown.current.failed], ["kept", false]);
  await React.act(async () => shown.current.reload());
  await refuse(1);
  assert.deepEqual([shown.current.data, shown.current.failed], ["kept", true]);
  await unmount();
  // The kept answer is still old when the tab opens again, until a read works.
  const again = await mount();
  assert.equal(again.shown.current.failed, true);
  await answer(2, "fresh");
  assert.deepEqual([again.shown.current.data, again.shown.current.failed], ["fresh", false]);
  await again.unmount();
});

test("a retry says that it runs, and the error stays until it ends", async () => {
  const { shown, unmount } = await mount();
  assert.equal(shown.current.loading, true);
  await refuse(0);
  assert.deepEqual([shown.current.failed, shown.current.loading], [true, false]);
  await React.act(async () => shown.current.reload());
  assert.deepEqual([shown.current.failed, shown.current.loading], [true, true]);
  await refuse(1);
  assert.deepEqual([shown.current.failed, shown.current.loading], [true, false]);
  await React.act(async () => shown.current.reload());
  await answer(2, "a");
  assert.deepEqual([shown.current.failed, shown.current.loading], [false, false]);
  await unmount();
});

test("another account starts with nothing, and nothing late of the former one gets in", async () => {
  let shown!: ReturnType<typeof useCachedResource<string>>;
  // Every answer that a render showed, so a single old frame fails the test.
  const seen: string[] = [];
  let account = "";
  function Probe() {
    shown = useCachedResource(KEY, fetcher);
    seen.push(`${account}:${shown.data}`);
    return null;
  }
  function Content({ email }: { email: string }) {
    const held = useResourceAccount(email);
    account = held;
    return React.createElement(Probe, { key: held });
  }
  const root = createRoot(document.createElement("div"));
  const signIn = (email: string) =>
    React.act(async () => root.render(React.createElement(Content, { email })));
  await signIn("a");
  await answer(0, "of a");
  await React.act(async () => shown.reload());
  const former = shown;
  await signIn("b");
  assert.equal(reads.length, 3);
  await answer(1, "late of a");
  await React.act(async () => {
    former.set("changed by a");
    former.reload();
  });
  assert.equal(reads.length, 3, "a tab of the former account starts no read");
  assert.deepEqual([former.stale(), shown.stale()], [true, false]);
  assert.equal(shown.data, undefined);
  await answer(2, "of b");
  assert.equal(shown.data, "of b");
  assert.deepEqual(
    seen.filter((entry) => entry.startsWith("b:") && entry.endsWith("a")),
    [],
  );
  await signIn("a");
  assert.equal(shown.data, undefined, "the former account's answers do not come back");
  await React.act(async () => root.unmount());
});
