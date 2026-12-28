import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const stubs: Record<string, string> = {
  "next/navigation": `
    const router = { replace() {} };
    export const useRouter = () => router;
    export const usePathname = () => "/explore";
    export const useSearchParams = () => globalThis.exploreTest.params;`,
  "@/shared/lib/api":
    "export const searchPublicDashboard = () => new Promise((resolve, reject) => globalThis.exploreTest.requests.push({ resolve, reject }));",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    const stub = stubs[specifier];
    if (stub) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stub)}` };
    }
    return nextResolve(specifier, context);
  },
});
const { useSemanticSearch } = await import("./use-semantic-search.ts");
const { createRoot } = await import("react-dom/client");

test("a new search keeps the old results, and another corpus never shows them", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test/explore" });
  const state = {
    params: new URLSearchParams(),
    requests: [] as Array<{ resolve: (data: unknown) => void; reject: (error: Error) => void }>,
  };
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
    exploreTest: state,
  });
  let current: ReturnType<typeof useSemanticSearch>["response"];
  // Every frame counts: a wrong first frame is a flash on the screen.
  let frames: Array<[loading: boolean, total: number]> = [];
  function Probe() {
    current = useSemanticSearch({ sessionUser: "user", sessionReady: true }).response;
    frames.push([current.loading, current.total]);
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const open = async (search: string) => {
    frames = [];
    state.params = new URLSearchParams(search);
    await React.act(async () => root.render(React.createElement(Probe)));
  };
  const answer = (index: number, total: number) =>
    React.act(async () => state.requests[index]!.resolve({ results: [], total }));
  try {
    await open("");
    assert.ok(
      frames.every(([loading]) => loading),
      "the first frame is loading, not empty",
    );
    await answer(0, 7);
    assert.equal(current!.loading, false);

    await open("q=cats");
    assert.ok(frames.every(([loading, total]) => loading && total === 7));
    await answer(1, 3);
    assert.deepEqual([current!.loading, current!.total], [false, 3]);

    await open("corpus=public");
    assert.ok(frames.every(([loading, total]) => loading && total === 0));
    await React.act(async () => state.requests[2]!.reject(new Error("offline")));
    assert.deepEqual([current!.loading, current!.total], [false, 0]);
    assert.ok(current!.error);
  } finally {
    await React.act(async () => root.unmount());
    dom.window.close();
  }
});
