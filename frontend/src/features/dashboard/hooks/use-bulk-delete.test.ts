import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { PaginatedJobsResponse } from "@/shared/types/api";

const stubs: Record<string, string> = {
  "@/shared/lib/api":
    "export const cancelJob = async () => {};" +
    "export const bulkDeleteJobs = (ids) => globalThis.bulkTestDelete(ids);",
  "@/shared/lib/terms": "export const TERMS = new Proxy({}, { get: () => '' });",
  "@/shared/lib/messages":
    "export const msg = (key) => key; export const formatMsg = (key) => key;",
  "@/shared/lib/user-error": "export const userErrorMessage = (err, text) => text;",
  "react-toastify":
    "const add = (text) => globalThis.bulkTestToasts.push(text);" +
    "export const toast = { success: add, error: add, info: add, warning: add, warn: add };",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier])
      return {
        shortCircuit: true,
        url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}`,
      };
    if (specifier.startsWith("@/"))
      return nextResolve(
        new URL(`../../../${specifier.slice(2)}.ts`, import.meta.url).href,
        context,
      );
    return nextResolve(specifier, context);
  },
});

const { useBulkDelete } = await import("./use-bulk-delete.ts");
const { createRoot } = await import("react-dom/client");

type Answer = { deleted: string[]; skipped: Array<{ optimization_id: string; reason: string }> };

/** Select r-1 and r-2 of three runs and confirm their delete. */
async function confirmDelete() {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  let resolve: (answer: Answer) => void = () => {};
  let reject: (error: Error) => void = () => {};
  const toasts: string[] = [];
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    Event: dom.window.Event,
    IS_REACT_ACT_ENVIRONMENT: true,
    bulkTestToasts: toasts,
    bulkTestDelete: () =>
      new Promise<Answer>((yes, no) => {
        resolve = yes;
        reject = no;
      }),
  });
  let hook: ReturnType<typeof useBulkDelete>;
  let data: PaginatedJobsResponse | null = null;
  function Probe() {
    const [state, setData] = React.useState<PaginatedJobsResponse | null>({
      items: ["r-1", "r-2", "r-3"].map((id) => ({ optimization_id: id, status: "success" })),
      total: 3,
    } as unknown as PaginatedJobsResponse);
    data = state;
    hook = useBulkDelete({ data: state, setData, setPageOffset: () => {}, fetchJobs: () => {} });
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  await React.act(async () => root.render(React.createElement(Probe)));
  await React.act(async () => {
    hook.setSelectedIds(new Set(["r-1", "r-2"]));
    hook.setBulkDeleteOpen(true);
  });
  await React.act(async () => void hook.confirmBulkDelete());
  return {
    toasts,
    state: () => ({
      rows: data!.items.map((job) => job.optimization_id),
      open: hook.bulkDeleteOpen,
      pending: hook.bulkDeleting,
      selected: [...hook.selectedIds],
    }),
    answer: (value: Answer) => React.act(async () => resolve(value)),
    fail: () => React.act(async () => reject(new Error("down"))),
    end: () => React.act(async () => root.unmount()),
  };
}

test("the runs stay, with the dialog pending, until the server answers", async () => {
  const view = await confirmDelete();
  try {
    assert.deepEqual(view.state(), {
      rows: ["r-1", "r-2", "r-3"],
      open: true,
      pending: true,
      selected: ["r-1", "r-2"],
    });
    await view.answer({ deleted: ["r-1", "r-2"], skipped: [] });
    assert.deepEqual(view.state(), { rows: ["r-3"], open: false, pending: false, selected: [] });
  } finally {
    await view.end();
  }
});

test("a failed delete keeps the runs and the selection, and shows an error", async () => {
  const view = await confirmDelete();
  try {
    await view.fail();
    assert.deepEqual(view.state(), {
      rows: ["r-1", "r-2", "r-3"],
      open: false,
      pending: false,
      selected: ["r-1", "r-2"],
    });
    assert.equal(view.toasts.length, 1);
  } finally {
    await view.end();
  }
});

test("a run that the server did not delete stays, and one that was gone already goes", async () => {
  const view = await confirmDelete();
  try {
    await view.answer({
      deleted: [],
      skipped: [
        { optimization_id: "r-1", reason: "active" },
        { optimization_id: "r-2", reason: "not_found" },
      ],
    });
    assert.deepEqual(view.state().rows, ["r-1", "r-3"]);
  } finally {
    await view.end();
  }
});
