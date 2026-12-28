import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { PaginatedJobsResponse } from "@/shared/types/api";

const stubs: Record<string, string> = {
  "react-toastify": "export const toast = { error: m => globalThis.jobsTest.toasts.push(m) };",
  "@/shared/lib/api": `
    export const listJobs = params => globalThis.jobsTest.load(params);
    export const getOptimizationCounts = async () => null;`,
  "@/features/sidebar": `
    const failed = () => {};
    export const loadRuns = async load => ({ ...(await load("hosted")), hostedFailed: false });
    export const useHostedRetry = () => ({ failed, pending: false, gaveUp: false, reloadKey: 0 });`,
  "@/shared/ui/resource-mode-switch":
    "export const useResourceMode = () => ({ web: globalThis.jobsTest.web });",
  "@/shared/hooks/use-source-swap": "export const useSourceSwap = () => false;",
  "@/shared/lib/messages": "export const msg = key => key;",
  "../constants": "export const FETCH_PAGE_SIZE = 20;",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/lib/list-edits") {
      const url = new URL("../../../shared/lib/list-edits.ts", import.meta.url).href;
      return { shortCircuit: true, url };
    }
    const stub = stubs[specifier];
    if (stub) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stub)}` };
    }
    return nextResolve(specifier, context);
  },
});

const { useJobsList } = await import("./use-jobs-list.ts");
const { createRoot } = await import("react-dom/client");

type Request = {
  offset: number;
  resolve: (page: PaginatedJobsResponse) => void;
  reject: (error: Error) => void;
};
const page = (total: number) => ({ items: [], total }) as unknown as PaginatedJobsResponse;

async function mount(
  run: (h: {
    requests: Request[];
    toasts: string[];
    list: () => ReturnType<typeof useJobsList>;
    answer: (index: number, total: number) => Promise<void>;
    fail: (index: number) => Promise<void>;
    goTo: (offset: number) => Promise<void>;
    pickSide: (web: boolean) => Promise<void>;
  }) => Promise<void>,
) {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  const requests: Request[] = [];
  const state = {
    web: true,
    toasts: [] as string[],
    load: ({ offset }: { offset: number }) =>
      new Promise((resolve, reject) => requests.push({ offset, resolve, reject })),
  };
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
    jobsTest: state,
  });
  let current: ReturnType<typeof useJobsList>;
  function Probe() {
    current = useJobsList({ sessionUser: "user", isAdmin: false });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  const render = () => React.act(async () => root.render(React.createElement(Probe)));
  try {
    await render();
    await run({
      requests,
      toasts: state.toasts,
      list: () => current,
      answer: (index, total) => React.act(async () => requests[index]!.resolve(page(total))),
      fail: (index) => React.act(async () => requests[index]!.reject(new Error("offline"))),
      goTo: (offset) => React.act(async () => current.setPageOffset(offset)),
      pickSide: async (web) => {
        state.web = web;
        await render();
      },
    });
  } finally {
    await React.act(async () => root.unmount());
    dom.window.close();
  }
}

test("a new page keeps the old rows and marks them until its own answer lands", () =>
  mount(async ({ list, answer, goTo, requests }) => {
    await answer(0, 60);
    assert.equal(list().pageLoading, false);
    await goTo(20);
    assert.equal(list().pageLoading, true);
    assert.equal(list().data?.total, 60);
    await goTo(40);
    assert.deepEqual(
      requests.map((r) => r.offset),
      [0, 20, 40],
    );
    await answer(2, 63);
    assert.equal(list().pageLoading, false);
    // The slow answer of the page that the user left does not replace the shown page.
    await answer(1, 99);
    assert.equal(list().data?.total, 63);
    assert.equal(list().pageOffset, 40);
  }));

test("a page that fails returns the pager to the rows on hand", () =>
  mount(async ({ list, answer, fail, goTo, toasts }) => {
    await answer(0, 60);
    await goTo(20);
    await fail(1);
    assert.equal(list().pageOffset, 0);
    assert.equal(list().pageLoading, false);
    assert.equal(list().data?.total, 60);
    assert.equal(list().error, null);
    assert.deepEqual(toasts, ["offline"]);
  }));

test("a failed first load is an error, and its retry is loading", () =>
  mount(async ({ list, answer, fail }) => {
    await fail(0);
    assert.equal(list().error, "offline");
    assert.equal(list().data, null);
    assert.equal(list().loading, false);
    let retry: Promise<void>;
    await React.act(async () => {
      retry = list().fetchJobs();
    });
    assert.equal(list().loading, true);
    await answer(1, 5);
    await retry!;
    assert.equal(list().loading, false);
    assert.equal(list().error, null);
    assert.equal(list().data?.total, 5);
  }));

test("the other side never keeps the rows of this side after a failed load", () =>
  mount(async ({ list, answer, fail, pickSide }) => {
    await answer(0, 60);
    await pickSide(false);
    assert.equal(list().swapping, true);
    await fail(1);
    assert.equal(list().data, null);
    assert.equal(list().error, "offline");
    assert.equal(list().swapping, false);
  }));
