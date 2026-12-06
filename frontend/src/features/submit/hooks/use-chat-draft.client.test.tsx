/*
 * node --test cannot load .tsx, so use-chat-draft.render.test.ts runs this
 * file through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

import type {
  ServerSetupDraft,
  ServerSetupDraftSlot,
  SetupDraftLock,
  SetupDraftSaveMark,
} from "@/shared/lib/api";

import type { WizardV2State } from "../lib/wizard-v2";
import type { ChatDraft, ChatDraftTiming } from "./use-chat-draft";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/chat",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const { createRoot } = await import("react-dom/client");
const { initialWizardV2State } = await import("../lib/wizard-v2");
const { SETUP_DRAFT_LOCKED_CODE, SETUP_SAVE_TRIES, chatDraftOf, chatDraftState } = await import(
  "../lib/setup-draft-sync"
);
const { useAgentPulse, useChatDraft } = await import("./use-chat-draft");

after(() => dom.window.close());

const ACCOUNT = "ada";
const AGENT = "agent:turn";
const FAST: ChatDraftTiming = {
  saveDelayMs: 20,
  saveRetryMs: 5,
  openRetryMs: 5,
  removeRetryMs: 5,
  callTimeoutMs: 1000,
};
// Only a flush can send a save before this wait ends.
const SLOW: ChatDraftTiming = { ...FAST, saveDelayMs: 60_000 };

function named(state: WizardV2State, objective: string): WizardV2State {
  return { ...state, task: { ...state.task, objective } };
}

/** One server row per chat with a revision and an edit lease, as SKY-1148 keeps it. */
class FakeServer {
  rows = new Map<string, { revision: number; draft: ServerSetupDraft | null }>();
  holder = new Map<string, string>();
  puts: Array<{ chat: string; objective: string | undefined; keepalive: boolean }> = [];
  tries = 0;
  /** The next puts that fail as a network drop. */
  failPuts = 0;
  /** Every lock call fails, so the first load never ends. */
  failLock = false;

  row(chat: string) {
    return this.rows.get(chat) ?? { revision: 0, draft: null };
  }
  slot(chat: string, changed: boolean): ServerSetupDraftSlot {
    const { revision, draft } = this.row(chat);
    return { revision, changed, draft };
  }
  /** Write a draft as another writer (the agent) does. */
  seed(chat: string, objective: string, name?: string) {
    const state = named(initialWizardV2State(), objective);
    if (name !== undefined) state.meta = { ...state.meta, name };
    const draft = chatDraftOf(ACCOUNT, state);
    this.rows.set(chat, { revision: this.row(chat).revision + 1, draft });
  }
  objective(chat: string) {
    return chatDraftState(ACCOUNT, this.row(chat).draft)?.task.objective;
  }
  name(chat: string) {
    return chatDraftState(ACCOUNT, this.row(chat).draft)?.meta.name;
  }
  check(chat: string, writer: string) {
    const holder = this.holder.get(chat);
    if (holder && holder !== writer)
      throw Object.assign(new Error("locked"), { code: SETUP_DRAFT_LOCKED_CODE });
  }
  get = async (chat: string) => this.slot(chat, false);
  put = async (
    chat: string,
    draft: ServerSetupDraft,
    base: number,
    mark: SetupDraftSaveMark,
    keepalive = false,
  ) => {
    this.tries += 1;
    if (this.failPuts > 0) {
      this.failPuts -= 1;
      throw new Error("network");
    }
    this.check(chat, mark.writer);
    this.puts.push({ chat, objective: chatDraftState(ACCOUNT, draft)?.task.objective, keepalive });
    const row = this.row(chat);
    if (row.revision !== base) return this.slot(chat, false);
    this.rows.set(chat, { revision: row.revision + 1, draft });
    return this.slot(chat, true);
  };
  delete = async (chat: string, revision: number, writer: string) => {
    this.check(chat, writer);
    const row = this.row(chat);
    if (row.revision !== revision) return this.slot(chat, false);
    this.rows.set(chat, { revision: row.revision + 1, draft: null });
    return this.slot(chat, true);
  };
  lock = async (chat: string, writer: string, takeOver = false): Promise<SetupDraftLock> => {
    if (this.failLock) throw new Error("network");
    const holder = this.holder.get(chat);
    const free = !holder || holder === writer || (takeOver && holder !== AGENT);
    if (free) this.holder.set(chat, writer);
    const now = this.holder.get(chat)!;
    return { held: now === writer, holder: now, agent: now === AGENT, expires_at: null };
  };
}

interface Seen {
  state: WizardV2State;
  draft: ChatDraft;
  edit: (objective: string) => void;
}

/** The provider's draft wiring: the setup, the edit marks, the sync and the agent pulse. */
function Harness({
  server,
  chat,
  pulse,
  timing,
  onRender,
}: {
  server: FakeServer;
  chat: string | null;
  pulse: number;
  timing: ChatDraftTiming;
  onRender: (seen: Seen) => void;
}) {
  const [state, setState] = React.useState(() => named(initialWizardV2State(), "blank"));
  const editedRef = React.useRef(false);
  const submittedRef = React.useRef(false);
  const loadDraft = React.useCallback((next: WizardV2State) => setState(next), []);
  const draft = useChatDraft({
    server,
    conversationId: chat,
    accountId: ACCOUNT,
    state,
    loadDraft,
    editedRef,
    submittedRef,
    timing,
  });
  // As the agent's pulse: an edit that writes the shared state's objective.
  useAgentPulse(pulse, () => {
    editedRef.current = true;
    setState((prev) => named(prev, `pulse ${pulse}`));
  });
  const edit = React.useCallback((objective: string) => {
    editedRef.current = true;
    setState((prev) => named(prev, objective));
  }, []);
  React.useLayoutEffect(() => onRender({ state, draft, edit }));
  return null;
}

async function waitFor(check: () => boolean, what: string, ms = 3000) {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) throw new Error(`timed out: ${what}`);
    await React.act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
  }
}

async function settle(ms = 80) {
  await React.act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

/** Mount the harness; `show` re-renders it, and a new `key` remounts it as the chat page does. */
async function mount(server: FakeServer, chat: string | null, { pulse = 0, timing = FAST } = {}) {
  const root = createRoot(document.createElement("div"));
  const seen: { current: Seen | null } = { current: null };
  const onRender = (next: Seen) => {
    seen.current = next;
  };
  const show = (props: { chat: string | null; pulse: number; key?: string }) =>
    React.act(async () =>
      root.render(
        <Harness
          key={props.key ?? "mount"}
          server={server}
          chat={props.chat}
          pulse={props.pulse}
          timing={timing}
          onRender={onRender}
        />,
      ),
    );
  await show({ chat, pulse });
  return {
    get now() {
      return seen.current as Seen;
    },
    show,
    edit: (objective: string) => React.act(async () => seen.current?.edit(objective)),
    unmount: () => React.act(async () => root.unmount()),
  };
}

void test("the chat's draft loads, and a view with no edit saves nothing", async () => {
  const server = new FakeServer();
  server.seed("chat-b", "B setup");
  const page = await mount(server, "chat-b");
  await waitFor(() => page.now.draft.synced, "synced");
  assert.equal(page.now.state.task.objective, "B setup");
  assert.equal(page.now.draft.lock, "edit");
  await settle();
  assert.equal(server.tries, 0);
  await page.edit("B edited");
  await waitFor(() => server.objective("chat-b") === "B edited", "edit saved");
  await page.unmount();
});

void test("a chat with no draft keeps none until an edit", async () => {
  const server = new FakeServer();
  const page = await mount(server, "chat-new");
  await waitFor(() => page.now.draft.synced, "synced");
  await settle();
  assert.equal(server.tries, 0);
  await page.edit("first edit");
  await waitFor(() => server.objective("chat-new") === "first edit", "edit saved");
  await page.unmount();
});

void test("an agent pulse from before the mount does not replay into the next chat", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "A setup");
  server.seed("chat-b", "B setup");
  // The agent pulsed three times in chat A.
  const page = await mount(server, "chat-a", { pulse: 3 });
  await waitFor(() => page.now.draft.synced, "A synced");
  // The chat page remounts the provider for chat B; the shared agent state keeps its tick.
  await page.show({ chat: "chat-b", pulse: 3, key: "chat-b" });
  await waitFor(() => page.now.draft.synced, "B synced");
  await settle();
  assert.equal(page.now.state.task.objective, "B setup");
  assert.equal(server.tries, 0);
  assert.equal(server.objective("chat-b"), "B setup");
  // A new pulse in chat B applies and saves.
  await page.show({ chat: "chat-b", pulse: 4, key: "chat-b" });
  assert.equal(page.now.state.task.objective, "pulse 4");
  await waitFor(() => server.objective("chat-b") === "pulse 4", "pulse saved");
  await page.unmount();
});

void test("an unsent edit goes out on a chat switch, an unmount and a closing page", async () => {
  const server = new FakeServer();
  const page = await mount(server, "chat-a", { timing: SLOW });
  await waitFor(() => page.now.draft.synced, "A synced");
  await page.edit("A unsent");
  await page.show({ chat: "chat-b", pulse: 0 });
  await waitFor(() => server.objective("chat-a") === "A unsent", "switch flush");
  assert.deepEqual(server.puts.at(-1), { chat: "chat-a", objective: "A unsent", keepalive: false });

  await waitFor(() => page.now.draft.synced, "B synced");
  await page.edit("B on close");
  await React.act(async () => {
    window.dispatchEvent(new window.Event("pagehide"));
  });
  await waitFor(() => server.objective("chat-b") === "B on close", "pagehide flush");
  assert.deepEqual(server.puts.at(-1), { chat: "chat-b", objective: "B on close", keepalive: true });

  await page.edit("B on unmount");
  await page.unmount();
  await waitFor(() => server.objective("chat-b") === "B on unmount", "unmount flush");
  assert.equal(server.puts.at(-1)?.keepalive, false);
  // A sent state does not go out again.
  const puts = server.puts.length;
  await settle();
  assert.equal(server.puts.length, puts);
});

void test("a failed save tries again, and stops with a status until the next edit", async () => {
  const server = new FakeServer();
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  server.failPuts = 2;
  await page.edit("after two drops");
  await waitFor(() => server.objective("chat-a") === "after two drops", "retried save");
  assert.equal(server.tries, 3);
  assert.equal(page.now.draft.saveFailed, false);

  server.tries = 0;
  server.failPuts = SETUP_SAVE_TRIES;
  await page.edit("network down");
  await waitFor(() => page.now.draft.saveFailed, "save failed status");
  assert.equal(server.tries, SETUP_SAVE_TRIES);
  await settle(200);
  assert.equal(server.tries, SETUP_SAVE_TRIES);
  assert.equal(server.objective("chat-a"), "after two drops");

  await page.edit("network back");
  await waitFor(() => server.objective("chat-a") === "network back", "next edit saved");
  await waitFor(() => !page.now.draft.saveFailed, "status cleared");
  await page.unmount();
});

void test("a new edit after failed saves gets all its tries again", async () => {
  const server = new FakeServer();
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  server.failPuts = SETUP_SAVE_TRIES;
  await page.edit("network down");
  await waitFor(() => page.now.draft.saveFailed, "save failed status");
  // The next edit meets drops too, but fewer than a full set of tries.
  server.tries = 0;
  server.failPuts = SETUP_SAVE_TRIES - 1;
  await page.edit("flaky network");
  await waitFor(() => server.objective("chat-a") === "flaky network", "saved on the last try");
  assert.equal(server.tries, SETUP_SAVE_TRIES);
  assert.equal(page.now.draft.saveFailed, false);
  await page.unmount();
});

void test("a closing page sends a body too large for keepalive as a normal request", async () => {
  const server = new FakeServer();
  const page = await mount(server, "chat-a", { timing: SLOW });
  await waitFor(() => page.now.draft.synced, "synced");
  const big = "x".repeat(60_000);
  await page.edit(big);
  await React.act(async () => {
    window.dispatchEvent(new window.Event("pagehide"));
  });
  await waitFor(() => server.objective("chat-a") === big, "pagehide flush");
  assert.equal(server.puts.at(-1)?.keepalive, false);
  await page.unmount();
});

void test("an edit during an existing chat's slow first load keeps the chat's other fields", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "chat A setup", "chat A name");
  server.failLock = true;
  const page = await mount(server, "chat-a");
  await settle(30);
  assert.equal(page.now.draft.synced, false);
  // The agent writes the objective while the near-blank page still loads.
  await page.show({ chat: "chat-a", pulse: 1 });
  server.failLock = false;
  await waitFor(() => page.now.draft.synced, "synced");
  assert.equal(page.now.state.task.objective, "pulse 1");
  assert.equal(page.now.state.meta.name, "chat A name");
  await waitFor(() => server.objective("chat-a") === "pulse 1", "edit saved");
  assert.equal(server.name("chat-a"), "chat A name");
  await page.unmount();
});

void test("a launch shows the agent's newer draft first", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "mine");
  server.holder.set("chat-a", AGENT);
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  assert.equal(page.now.draft.lock, "agent");
  // The agent saves while it holds the lease; this page did not read it yet.
  server.seed("chat-a", "agent's setup");
  let ready: string | undefined;
  await React.act(async () => {
    ready = await page.now.draft.prepareLaunch();
  });
  assert.equal(ready, "ready");
  assert.equal(page.now.state.task.objective, "agent's setup");
  assert.equal(server.tries, 0);
  await page.unmount();
});

void test("a launch while this page holds the lease keeps its unsent edit over the newer draft", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "mine");
  const page = await mount(server, "chat-a", { timing: SLOW });
  await waitFor(() => page.now.draft.synced, "synced");
  await page.edit("my unsent edit");
  server.seed("chat-a", "other tab");
  let ready: string | undefined;
  await React.act(async () => {
    ready = await page.now.draft.prepareLaunch();
  });
  assert.equal(ready, "ready");
  assert.equal(page.now.state.task.objective, "my unsent edit");
  await page.unmount();
});

void test("a launch waits while the chat's draft has not loaded", async () => {
  const server = new FakeServer();
  server.failLock = true;
  const page = await mount(server, "chat-a");
  await settle(30);
  assert.equal(page.now.draft.synced, false);
  assert.equal(await page.now.draft.prepareLaunch(), "syncing");
  await page.unmount();

  // A setup with no chat yet lives only on the page, so it launches at once.
  const blank = await mount(new FakeServer(), null);
  assert.equal(await blank.now.draft.prepareLaunch(), "ready");
  await blank.unmount();
});

void test("a take over in a chat that had no draft shows the other tab's setup, and an edit keeps it", async () => {
  const server = new FakeServer();
  server.holder.set("chat-a", "page-other");
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  assert.equal(page.now.draft.lock, "other");
  // The other tab saves the chat's first draft.
  server.seed("chat-a", "other tab setup", "other tab name");
  await React.act(async () => page.now.draft.takeOver());
  await waitFor(() => page.now.state.task.objective === "other tab setup", "other tab's draft shown");
  assert.equal(page.now.draft.lock, "edit");
  await page.edit("my edit");
  await waitFor(() => server.objective("chat-a") === "my edit", "edit saved");
  assert.equal(server.name("chat-a"), "other tab name");
  await page.unmount();
});

void test("a launch in a chat that had no draft shows the agent's first draft", async () => {
  const server = new FakeServer();
  server.holder.set("chat-a", AGENT);
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  server.seed("chat-a", "agent's setup");
  let ready: string | undefined;
  await React.act(async () => {
    ready = await page.now.draft.prepareLaunch();
  });
  assert.equal(ready, "ready");
  assert.equal(page.now.state.task.objective, "agent's setup");
  await page.unmount();
});
