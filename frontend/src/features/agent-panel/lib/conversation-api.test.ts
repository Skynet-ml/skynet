import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

// toSummary needs only sourceKey; the other `@/` imports are stubbed so the module loads.
const stubs: Record<string, string> = {
  "@/shared/ui/agent/message-time": "export const parseMessageTime = () => undefined;",
  "@/shared/ui/agent/turn-stats": "export const parseTurnStats = () => undefined;",
  "@/shared/lib/thinking-segments": "export const parseThinkingRows = () => undefined;",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({});",
  "@/shared/lib/api":
    "export const apiUrl = (p) => p; export const fetchWithAuthRetry = (...a) => fetch(...a);" +
    "export const hostedRunsAvailable = () => false; export const webPicked = () => false;",
  "@/shared/lib/api-route":
    "export const sourceKey = (s, id) => (s === 'hosted' ? 'hosted:' + id : id);" +
    "export const parseSourceKey = (k) => ({ source: 'local', id: k });",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (stubs[specifier]) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stubs[specifier])}` };
    }
    if (specifier.startsWith("./") && !specifier.endsWith(".ts")) {
      return nextResolve(`${specifier}.ts`, context);
    }
    return nextResolve(specifier, context);
  },
});

const { toSummary } = await import("./conversation-api.ts");

const ROW = {
  id: "c1",
  title: "Tune the prompt",
  pinned: false,
  archived_at: null,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-02T00:00:00Z",
};

test("toSummary reads a GitHub repository and a local folder as the chat's workspace", () => {
  assert.deepEqual(
    toSummary({ ...ROW, workspace: { repo_provider: "github", repository: "acme/ranker", repo_path: null } })
      .workspace,
    { provider: "github", repository: "acme/ranker", path: null, branch: null },
  );
  assert.deepEqual(
    toSummary({
      ...ROW,
      workspace: { repo_provider: "github", repository: "acme/ranker", repo_path: null, repo_branch: "dev" },
    }).workspace,
    { provider: "github", repository: "acme/ranker", path: null, branch: "dev" },
  );
  assert.deepEqual(
    toSummary({ ...ROW, workspace: { repo_provider: "local", repository: null, repo_path: "/Users/me/ranker" } })
      .workspace,
    { provider: "local", repository: null, path: "/Users/me/ranker", branch: null },
  );
});

test("toSummary reads a missing, null or malformed workspace as no workspace", () => {
  assert.equal(toSummary(ROW).workspace, null);
  assert.equal(toSummary({ ...ROW, workspace: null }).workspace, null);
  assert.equal(
    toSummary({ ...ROW, workspace: { repo_provider: "svn", repository: "a/b", repo_path: null } }).workspace,
    null,
  );
  assert.equal(
    toSummary({ ...ROW, workspace: { repo_provider: "github", repository: " ", repo_path: null } }).workspace,
    null,
  );
  assert.equal(
    toSummary({ ...ROW, workspace: { repo_provider: "local", repository: null, repo_path: null } }).workspace,
    null,
  );
});

const { savePaneTabs } = await import("./conversation-api.ts");
const { adoptPaneTabs, notePaneTabs, readPaneTabs, takeAdopted } = await import("./pane-tabs-api.ts");

test("savePaneTabs notes the tabs while the save runs and drops them if it fails", async () => {
  const realFetch = globalThis.fetch;
  const older = { tabs: [], active: "library" };
  const newer = { tabs: [], active: "tasks" };
  try {
    globalThis.fetch = async () => new Response("no", { status: 500 });
    assert.equal(await savePaneTabs("c-save", older), false);
    assert.equal(readPaneTabs().tabs.has("c-save"), false);
    globalThis.fetch = async (_url, init) => {
      assert.deepEqual(JSON.parse(String(init?.body)), { pane_tabs: older });
      return Response.json(ROW);
    };
    assert.equal(await savePaneTabs("c-save", older), true);
    assert.deepEqual(readPaneTabs().tabs.get("c-save"), older);

    // A return to the chat before the server answers reads the newer tabs.
    let answer: (response: Response) => void = () => {};
    globalThis.fetch = () => new Promise<Response>((resolve) => (answer = resolve));
    const failing = savePaneTabs("c-save", newer);
    assert.deepEqual(readPaneTabs().tabs.get("c-save"), newer);
    answer(new Response("no", { status: 500 }));
    assert.equal(await failing, false);
    assert.deepEqual(readPaneTabs().tabs.get("c-save"), older);

    // A failed save does not undo a later note.
    const later = savePaneTabs("c-save", newer);
    notePaneTabs("c-save", { tabs: [], active: null });
    answer(new Response("no", { status: 500 }));
    assert.equal(await later, false);
    assert.deepEqual(readPaneTabs().tabs.get("c-save"), { tabs: [], active: null });
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("an adoption holds until the pane takes it", () => {
  adoptPaneTabs("c-new");
  assert.equal(readPaneTabs().adopted, "c-new");
  assert.equal(readPaneTabs().tabs.has("c-new"), true);
  takeAdopted();
  assert.equal(readPaneTabs().adopted, null);
});
