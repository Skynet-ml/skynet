import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const stubs: Record<string, string> = {
  "next-auth/react": `
    const session = { data: { backendAccessToken: "token" }, status: "authenticated" };
    export const useSession = () => session;`,
  "@/shared/lib/api": `
    export const setApiAuthToken = () => {};
    export const listDatasetEntries = async () => ({ datasets: [{ id: "a", updated_at: "2026" }] });
    export const listDatasets = () => globalThis.storageScan;`,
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
const { useWorkspaceSummary } = await import("./use-workspace-summary.ts");
const { createRoot } = await import("react-dom/client");

test("the dataset list shows before the slow storage scan ends", async () => {
  const dom = new JSDOM("<div id='root'></div>", { url: "https://desktop.test" });
  let finishScan: (value: unknown) => void = () => {};
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
    storageScan: new Promise((resolve) => (finishScan = resolve)),
  });
  let current: ReturnType<typeof useWorkspaceSummary>;
  function Probe() {
    current = useWorkspaceSummary();
    return null;
  }
  const root = createRoot(document.getElementById("root")!);
  try {
    await React.act(async () => root.render(React.createElement(Probe)));
    assert.equal(current!.loading, false);
    assert.equal(current!.datasets?.total, 1);
    assert.equal(current!.usageLoading, true);
    const usage = { used_bytes: 5 };
    await React.act(async () => finishScan({ usage }));
    assert.equal(current!.usageLoading, false);
    assert.deepEqual(current!.usage, usage);
  } finally {
    await React.act(async () => root.unmount());
    dom.window.close();
  }
});
