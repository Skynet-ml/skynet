/*
 * Checks contracts/run-setup/patch-cases.json against the web app's own path from
 * a tool result to the stored setup, and from there to the agent's next turn: the shared wizard state, the wizard provider
 * and its draft sync, with a server that is only a fake `fetch`.
 *
 * node --test cannot load .tsx, so this file runs itself again through jiti.
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import type { ServerSetupDraftSlot } from "@/shared/lib/api";

import type { WizardV2State } from "./wizard-v2";

interface Change {
  path: string[];
  value?: unknown;
  removed?: true;
}

interface Case {
  name: string;
  /** A name in `sessions`; null when the chat has no setup yet. */
  stored: string | null;
  results: Array<{ tool: string; wizard_state: Record<string, unknown> }>;
  changes: Change[];
  phone?: { changes: Change[]; left_out: string[] };
}

interface Contract {
  /** The `wizard_state` of the next turn, by the name of the stored session. */
  agent_state: {
    browser_only: Record<string, string>;
    sessions: Record<string, Record<string, unknown>>;
  };
  fields: {
    applied: string[];
    left_out: Record<string, string>;
    not_stored: Record<string, string>;
    request_names: Record<string, string>;
    web_names: Record<string, string>;
  };
  new_session: Record<string, unknown>;
  sessions: Record<string, Change[]>;
  staged_datasets: Record<string, { columns: string[]; rows: unknown[] }>;
  cases: Case[];
}

const file = fileURLToPath(import.meta.url);
const root = path.resolve(path.dirname(file), "../../../../..");
const frontend = path.join(root, "frontend");
const read = (name: string) => readFileSync(path.join(root, name), "utf8");
const contract = JSON.parse(read("contracts/run-setup/patch-cases.json")) as Contract;

const ACCOUNT = "ada";
const SESSION_KEY = "skynet.wizard.session.v1";
const CHILD = "DRAFT_PATCH_CONTRACT_CHILD";

function changed(state: Record<string, unknown>, changes: Change[]): Record<string, unknown> {
  const next = structuredClone(state);
  for (const change of changes) {
    const names = [...change.path];
    const last = names.pop()!;
    let parent = next;
    for (const name of names) parent = (parent[name] ??= {}) as Record<string, unknown>;
    if (change.removed) delete parent[last];
    else parent[last] = change.value;
  }
  return next;
}

function storedState(name: string | null): Record<string, unknown> | null {
  return name === null ? null : changed(contract.new_session, contract.sessions[name]!);
}

if (process.env[CHILD]) await checkCases();
else {
  void test("the web app stores each patch as the contract says", () => {
    const result = spawnSync(path.join(frontend, "node_modules/.bin/jiti"), [file], {
      cwd: frontend,
      encoding: "utf8",
      env: {
        ...process.env,
        [CHILD]: "1",
        NODE_TEST_CONTEXT: undefined,
        JITI_ALIAS: JSON.stringify({ "@/": `${path.join(frontend, "src")}/` }),
        JITI_JSX: "1",
      },
    });
    assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
  });

  void test("the contract names each field that a patch can hold", () => {
    const { applied, left_out, not_stored, request_names, web_names } = contract.fields;
    const named = [...applied, ...Object.keys(left_out), ...Object.keys(not_stored)];
    assert.equal(new Set(named).size, named.length, "a field is in two lists");

    const router = read("backend/core/api/routers/wizard.py");
    const request = router.slice(
      router.indexOf("class WizardUpdateRequest"),
      router.indexOf("class WizardUpdateResponse"),
    );
    const asked = [...request.matchAll(/^ {4}(\w+): [\s\S]*?(?=^ {4}\w+: |(?![\s\S]))/gm)].map(
      ([text, name]) => /^ {8}alias="(\w+)"/m.exec(text!)?.[1] ?? name!,
    );
    assert.ok(asked.length > 15, "the fields of WizardUpdateRequest were not found");
    // The form's cases also cover the fields of the other tools, such as the file tools.
    const form = read("frontend/src/features/submit/hooks/use-unified-wizard.tsx");
    const loop = form.slice(
      form.indexOf("for (const key of branchLast(keys))"),
      form.indexOf("if (rolesWritten)"),
    );
    const written = [...loop.matchAll(/case "(\w+)":/g)].map(([, name]) => name!);
    assert.ok(written.length > 15, "the fields that the form writes were not found");
    const known = new Set(named);
    const missing = [
      ...asked.map((name) => request_names[name] ?? name),
      ...written.map((name) => web_names[name] ?? name),
    ].filter((name) => !known.has(name));
    assert.deepEqual(missing, [], "add these fields to contracts/run-setup/patch-cases.json");

    const covered = new Set(
      contract.cases.flatMap((item) =>
        item.results.flatMap((result) => Object.keys(result.wizard_state)),
      ),
    );
    assert.deepEqual(named.filter((name) => !covered.has(name)), [], "a field has no case");
  });
}

/** Mount the wizard for each case, write the case's results as the chat does, and read the last save. */
async function checkCases(): Promise<void> {
  const React = await import("react");
  const { JSDOM } = await import("jsdom");
  const dom = new JSDOM("<!doctype html><html><body></body></html>", {
    url: "https://example.test/chat",
    pretendToBeVisual: true,
  });
  const noop = () => undefined;
  const matchMedia = () => ({
    matches: false,
    addEventListener: noop,
    removeEventListener: noop,
    addListener: noop,
    removeListener: noop,
  });
  Object.assign(dom.window, { matchMedia });
  // The save waits 1.5 s for the next change. The order of the timers stays the same.
  const wait = globalThis.setTimeout;
  const quick = (run: (...args: unknown[]) => void, ms = 0, ...args: unknown[]) =>
    wait(run, ms / 50, ...args);
  Object.assign(globalThis, {
    React,
    window: dom.window,
    self: dom.window,
    document: dom.window.document,
    HTMLElement: dom.window.HTMLElement,
    Element: dom.window.Element,
    Node: dom.window.Node,
    localStorage: dom.window.localStorage,
    sessionStorage: dom.window.sessionStorage,
    matchMedia,
    setTimeout: quick,
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: dom.window.navigator,
  });

  const slots = new Map<string, ServerSetupDraftSlot>();
  const answer = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json" },
    });
  globalThis.fetch = async (input, init) => {
    const url = new URL(input instanceof Request ? input.url : input, "https://example.test");
    const body = typeof init?.body === "string" ? (JSON.parse(init.body) as unknown) : null;
    if (url.pathname.endsWith("/wizard/setup-draft/lock")) {
      const { writer } = body as { writer: string };
      return answer({ held: true, holder: writer, agent: false, expires_at: null });
    }
    const chat = url.searchParams.get("conversation_id");
    if (url.pathname.endsWith("/wizard/setup-draft") && chat) {
      const slot = slots.get(chat)!;
      if (init?.method !== "PUT") return answer(slot);
      if (Number(url.searchParams.get("base_revision")) !== slot.revision)
        return answer({ ...slot, changed: false });
      const next: ServerSetupDraftSlot = {
        revision: slot.revision + 1,
        changed: true,
        draft: body as ServerSetupDraftSlot["draft"],
        writer: url.searchParams.get("writer"),
        seq: Number(url.searchParams.get("seq")),
      };
      slots.set(chat, next);
      return answer(next);
    }
    const staged = /\/datasets\/staged\/([^/]+)$/.exec(url.pathname)?.[1];
    const dataset = staged && contract.staged_datasets[staged];
    if (dataset) {
      // The form reads the setup again after a write, and rows that come before that read get lost.
      await new Promise((resolve) => wait(resolve, 15));
      return answer({ staged_dataset_id: staged, ...dataset, row_count: dataset.rows.length });
    }
    // The other reads only fill menus and hints.
    return answer({ detail: "not here" }, 404);
  };

  const { createRoot } = await import("react-dom/client");
  const { SessionProvider } = await import("next-auth/react");
  const { AppRouterContext } = await import(
    "next/dist/shared/lib/app-router-context.shared-runtime"
  );
  const { BalanceProvider } = await import("@/features/billing/providers/balance-provider");
  const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
  const { WizardStateProvider, extractWizardPatch, useWizardStateOptional } = await import(
    "@/features/agent-panel/hooks/use-wizard-state"
  );
  const { ExecutionBudgetProvider } = await import("../hooks/use-execution-budget");
  const { WizardV2Provider } = await import("../hooks/use-unified-wizard");
  const { initialWizardV2State } = await import("./wizard-v2");

  const h = React.createElement;
  const router = {
    push: noop,
    replace: noop,
    refresh: noop,
    prefetch: noop,
    back: noop,
    forward: noop,
  };
  const session = { user: { name: ACCOUNT }, expires: "2999-01-01T00:00:00Z" };
  const pause = (ms: number) =>
    React.act(async () => {
      await new Promise((resolve) => wait(resolve, ms));
    });
  // Some reads log their failure; only the checks below may write.
  Object.assign(console, { error: noop, warn: noop });

  assert.deepEqual(contract.new_session, JSON.parse(JSON.stringify(initialWizardV2State())));

  /** Open the wizard of a chat, as the chat's Setup tab does. */
  const open = async (chat: string, before: Record<string, unknown> | null) => {
    slots.set(chat, {
      revision: before ? 1 : 0,
      changed: false,
      draft: before && {
        left_at: 1,
        values: { [SESSION_KEY]: JSON.stringify({ account: ACCOUNT, state: before }) },
        chat: null,
        staged_dataset_id: null,
      },
      writer: before ? "page-1" : null,
      seq: before ? 1 : null,
    });
    let shared: ReturnType<typeof useWizardStateOptional> = null;
    const Chat = () => {
      shared = useWizardStateOptional();
      return null;
    };
    const page = createRoot(document.createElement("div"));
    await React.act(async () =>
      page.render(
        h(
          SessionProvider,
          { session, refetchOnWindowFocus: false, children: null },
          h(
            AppRouterContext.Provider,
            { value: router },
            h(
              UserPrefsProvider,
              null,
              h(
                BalanceProvider,
                null,
                h(
                  WizardStateProvider,
                  null,
                  h(Chat),
                  h(
                    ExecutionBudgetProvider,
                    null,
                    h(WizardV2Provider, {
                      accountId: ACCOUNT,
                      conversationId: chat,
                      cloneId: null,
                      children: null,
                    }),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
    await pause(40);
    return { page, shared: () => shared! };
  };

  const failures: string[] = [];
  const { browser_only, sessions } = contract.agent_state;
  assert.deepEqual(
    Object.keys(sessions).sort(),
    ["new", ...Object.keys(contract.sessions)].sort(),
    "each session needs its agent_state",
  );
  for (const [name, expected] of Object.entries(sessions)) {
    const { page, shared } = await open(`agent-${name}`, storedState(name === "new" ? null : name));
    // The chat sends this state with each message, without the fields that have no value.
    const sent = JSON.parse(JSON.stringify(shared().state)) as Record<string, unknown>;
    for (const field of Object.keys(browser_only)) delete sent[field];
    try {
      assert.deepEqual(sent, expected);
    } catch (error) {
      failures.push(`agent state of ${name}:\n${(error as Error).message}`);
    }
    await React.act(async () => page.unmount());
  }

  for (const [index, item] of contract.cases.entries()) {
    const chat = `chat-${index}`;
    const before = storedState(item.stored);
    const { page, shared } = await open(chat, before);
    for (const { wizard_state } of item.results) {
      const patch = extractWizardPatch({ wizard_state });
      await React.act(async () => shared().applyAgentPatch(patch));
      await pause(10);
    }
    const expected = changed(before ?? contract.new_session, item.changes);
    const saved = () => {
      const text = slots.get(chat)!.draft?.values[SESSION_KEY];
      return text
        ? (JSON.parse(text) as { account: string; state: WizardV2State })
        : { account: ACCOUNT, state: null };
    };
    const matches = () => {
      try {
        assert.deepEqual(saved(), { account: ACCOUNT, state: expected });
        return null;
      } catch (error) {
        return (error as Error).message;
      }
    };
    // A save comes after each write, so a case with no change must wait for it too.
    let problem: string | null = null;
    for (let tries = 0; tries < 60; tries += 1) {
      await pause(20);
      problem = matches();
      if (!problem && slots.get(chat)!.revision > (before ? 1 : 0)) break;
    }
    if (problem) failures.push(`${item.name}:\n${problem}`);
    await React.act(async () => page.unmount());
  }
  process.stdout.write(`${contract.cases.length} cases, ${failures.length} failed\n`);
  if (failures.length > 0) process.stderr.write(`${failures.join("\n\n")}\n`);
  process.exit(failures.length > 0 ? 1 : 0);
}
