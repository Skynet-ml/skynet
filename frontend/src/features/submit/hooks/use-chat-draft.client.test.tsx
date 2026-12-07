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
const { removeAgentLaunchedDraft, useAgentPulse, useChatDraft } = await import("./use-chat-draft");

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

// The server's edit lease lasts this long unless the page renews it (SKY-1148).
const LEASE_MS = 30_000;

interface Row {
  revision: number;
  draft: ServerSetupDraft | null;
  /** The page and count of the save that made the revision; null for the agent's writes. */
  writer: string | null;
  seq: number | null;
}

/** One server row per chat with a revision and an edit lease, as SKY-1148 keeps it. */
class FakeServer {
  rows = new Map<string, Row>();
  /** The lease holders; one set here directly (the agent, another tab) never ends. */
  holder = new Map<string, string>();
  heldUntil = new Map<string, number>();
  puts: Array<{ chat: string; objective: string | undefined; keepalive: boolean }> = [];
  tries = 0;
  deletes = 0;
  /** The next puts that fail as a network drop. */
  failPuts = 0;
  /** Every lock call fails, so the first load never ends. */
  failLock = false;
  /** The next put lands, but its answer never reaches the page. */
  loseNextAnswer = false;
  /** The next put lands at once but its answer waits for `release`. */
  holdNextAnswer = false;
  release: () => void = () => undefined;
  /** Another writer saves just before the next delete lands. */
  saveBeforeDelete: string | null = null;
  /** The highest count that each chat's writer sent; the server keeps max(seq, last) (SKY-1148). */
  seqs = new Map<string, number>();

  row(chat: string): Row {
    return this.rows.get(chat) ?? { revision: 0, draft: null, writer: null, seq: null };
  }
  slot(chat: string, changed: boolean): ServerSetupDraftSlot {
    const { revision, draft, writer, seq } = this.row(chat);
    return { revision, changed, draft, writer, seq };
  }
  /** Write a draft as another writer (the agent) does. */
  seed(chat: string, objective: string, name?: string) {
    const state = named(initialWizardV2State(), objective);
    if (name !== undefined) state.meta = { ...state.meta, name };
    this.seedState(chat, state);
  }
  /** Write a whole setup as another writer does. */
  seedState(chat: string, state: WizardV2State) {
    const draft = chatDraftOf(ACCOUNT, state);
    this.rows.set(chat, { revision: this.row(chat).revision + 1, draft, writer: null, seq: null });
  }
  objective(chat: string) {
    return chatDraftState(ACCOUNT, this.row(chat).draft)?.task.objective;
  }
  name(chat: string) {
    return chatDraftState(ACCOUNT, this.row(chat).draft)?.meta.name;
  }
  /** The live lease holder; a page's lease ends when nobody renews it. */
  live(chat: string) {
    const until = this.heldUntil.get(chat);
    if (until !== undefined && until < Date.now()) {
      this.holder.delete(chat);
      this.heldUntil.delete(chat);
    }
    return this.holder.get(chat);
  }
  check(chat: string, writer: string) {
    const holder = this.live(chat);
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
    const key = `${chat} ${mark.writer}`;
    const seq = Math.max(mark.seq, this.seqs.get(key) ?? 0);
    this.seqs.set(key, seq);
    this.rows.set(chat, { revision: row.revision + 1, draft, writer: mark.writer, seq });
    if (this.loseNextAnswer) {
      this.loseNextAnswer = false;
      throw new Error("network");
    }
    const answer = this.slot(chat, true);
    if (this.holdNextAnswer) {
      this.holdNextAnswer = false;
      await new Promise<void>((resolve) => {
        this.release = resolve;
      });
    }
    return answer;
  };
  delete = async (chat: string, revision: number, writer: string) => {
    this.deletes += 1;
    this.check(chat, writer);
    if (this.saveBeforeDelete !== null) {
      this.seed(chat, this.saveBeforeDelete);
      this.saveBeforeDelete = null;
    }
    const row = this.row(chat);
    if (row.revision !== revision) return this.slot(chat, false);
    this.rows.set(chat, { revision: row.revision + 1, draft: null, writer: null, seq: null });
    return this.slot(chat, true);
  };
  lock = async (chat: string, writer: string, takeOver = false): Promise<SetupDraftLock> => {
    if (this.failLock) throw new Error("network");
    const holder = this.live(chat);
    const free = !holder || holder === writer || (takeOver && holder !== AGENT);
    if (free) {
      this.holder.set(chat, writer);
      this.heldUntil.set(chat, Date.now() + LEASE_MS);
    }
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
  account = ACCOUNT,
  pulse,
  starts = 0,
  timing,
  onRender,
  loads,
}: {
  server: FakeServer;
  chat: string | null;
  account?: string;
  pulse: number;
  /** The agent's starts, which write the draft on the server and send no field. */
  starts?: number;
  timing: ChatDraftTiming;
  onRender: (seen: Seen) => void;
  /** Each draft load's agent flag, in order. */
  loads: Array<boolean | undefined>;
}) {
  const [state, setState] = React.useState(() => named(initialWizardV2State(), "blank"));
  const editedRef = React.useRef(false);
  const submittedRef = React.useRef(false);
  const loadDraft = React.useCallback(
    (next: WizardV2State, fromAgent?: boolean) => {
      loads.push(fromAgent);
      setState(next);
    },
    [loads],
  );
  const draft = useChatDraft({
    server,
    conversationId: chat,
    accountId: account,
    state,
    loadDraft,
    editedRef,
    submittedRef,
    serverWrites: starts,
    timing,
  });
  // As the agent's pulse: an edit that writes the shared state's objective.
  useAgentPulse(pulse, () => {
    editedRef.current = true;
    draft.noteAgentWrite();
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
  const loads: Array<boolean | undefined> = [];
  const onRender = (next: Seen) => {
    seen.current = next;
  };
  const show = (props: { chat: string | null; pulse: number; key?: string; account?: string; starts?: number }) =>
    React.act(async () =>
      root.render(
        <Harness
          key={props.key ?? "mount"}
          server={server}
          chat={props.chat}
          account={props.account}
          pulse={props.pulse}
          starts={props.starts}
          timing={timing}
          onRender={onRender}
          loads={loads}
        />,
      ),
    );
  await show({ chat, pulse });
  return {
    get now() {
      return seen.current as Seen;
    },
    show,
    loads,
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

void test("stored tells whether the server holds the chat's draft (SKY-1164)", async () => {
  const server = new FakeServer();
  // A setup with no chat keeps no draft.
  const blank = await mount(server, null);
  await settle();
  assert.equal(blank.now.draft.stored, false);
  await blank.unmount();
  // A chat with no draft has none stored until an edit saves one.
  const fresh = await mount(server, "chat-new");
  await waitFor(() => fresh.now.draft.synced, "synced");
  assert.equal(fresh.now.draft.stored, false);
  await fresh.edit("first edit");
  await waitFor(() => fresh.now.draft.stored, "saved draft stored");
  await fresh.unmount();
  // The agent's draft counts once the page reads it.
  const agent = await mount(server, "chat-agent");
  await waitFor(() => agent.now.draft.synced, "agent chat synced");
  assert.equal(agent.now.draft.stored, false);
  server.seed("chat-agent", "agent setup");
  await agent.show({ chat: "chat-agent", pulse: 1 });
  await waitFor(() => agent.now.draft.stored, "agent draft stored");
  await agent.unmount();
  // A draft already on the server is stored from the first load.
  const seeded = await mount(server, "chat-new");
  await waitFor(() => seeded.now.draft.synced, "seeded synced");
  assert.equal(seeded.now.draft.stored, true);
  await seeded.unmount();
});

void test("an agent start with no pulse reads the draft it wrote (SKY-1164)", async () => {
  const server = new FakeServer();
  const page = await mount(server, "chat-start");
  await waitFor(() => page.now.draft.synced, "synced");
  assert.equal(page.now.draft.stored, false);
  // The start writes the draft on the server; its result sends no field to the page.
  server.seed("chat-start", "started setup");
  await page.show({ chat: "chat-start", pulse: 0, starts: 1 });
  await waitFor(() => page.now.draft.stored, "started draft stored");
  assert.equal(page.now.state.task.objective, "started setup");
  await settle();
  assert.equal(server.tries, 0);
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
  // The chat page remounts the provider for each chat.
  await page.show({ chat: "chat-b", pulse: 0, key: "chat-b" });
  await waitFor(() => server.objective("chat-a") === "A unsent", "switch flush");
  assert.deepEqual(server.puts.at(-1), { chat: "chat-a", objective: "A unsent", keepalive: false });

  await waitFor(() => page.now.draft.synced, "B synced");
  await page.edit("B on close");
  await React.act(async () => {
    window.dispatchEvent(new window.Event("pagehide"));
  });
  await waitFor(() => server.objective("chat-b") === "B on close", "pagehide flush");
  assert.deepEqual(server.puts.at(-1), {
    chat: "chat-b",
    objective: "B on close",
    keepalive: true,
  });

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

void test("the root deletes an agent-launched draft only when no wizard shows the chat", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "A setup");
  server.seed("chat-b", "B setup");
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  // The wizard of chat A deletes its own draft, so the root sends no delete.
  assert.equal(removeAgentLaunchedDraft(server, "chat-a", ACCOUNT), null);
  assert.equal(await removeAgentLaunchedDraft(server, "chat-b", ACCOUNT), true);
  assert.equal(server.objective("chat-b"), undefined);
  assert.equal(server.objective("chat-a"), "A setup");
  assert.equal(server.deletes, 1);
  await page.unmount();
  assert.equal(await removeAgentLaunchedDraft(server, "chat-a", ACCOUNT), true);
  assert.equal(server.objective("chat-a"), undefined);
});

void test("a launch stops when the newer draft changes the files that the screen checked", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "mine");
  server.holder.set("chat-a", AGENT);
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  const state = named(initialWizardV2State(), "mine");
  server.seedState("chat-a", {
    ...state,
    workspace: { ...state.workspace, runCode: "print('new')" },
  });
  let ready: string | undefined;
  await React.act(async () => {
    ready = await page.now.draft.prepareLaunch();
  });
  assert.equal(ready, "changed");
  assert.equal(page.now.state.workspace.runCode, "print('new')");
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
  await waitFor(
    () => page.now.state.task.objective === "other tab setup",
    "other tab's draft shown",
  );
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

void test("a return to a chat soon after leaving it keeps the setup editable", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "A setup");
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "A synced");
  assert.equal(page.now.draft.lock, "edit");
  await page.show({ chat: "chat-b", pulse: 0, key: "chat-b" });
  await waitFor(() => page.now.draft.synced, "B synced");
  // Back to chat A well within its 30 s lease.
  await page.show({ chat: "chat-a", pulse: 0, key: "chat-a-again" });
  await waitFor(() => page.now.draft.synced, "A synced again");
  assert.equal(page.now.draft.lock, "edit");
  await page.edit("A edited");
  await waitFor(() => server.objective("chat-a") === "A edited", "edit saved");
  await page.unmount();
});

void test("a reload of the page keeps the chat's setup editable", async () => {
  const server = new FakeServer();
  const first = await mount(server, "chat-a");
  await waitFor(() => first.now.draft.synced, "synced");
  await first.edit("before reload");
  await waitFor(() => server.objective("chat-a") === "before reload", "edit saved");
  await first.unmount();
  const again = await mount(server, "chat-a");
  await waitFor(() => again.now.draft.synced, "synced after reload");
  assert.equal(again.now.draft.lock, "edit");
  assert.equal(again.now.state.task.objective, "before reload");
  await again.edit("after reload");
  await waitFor(() => server.objective("chat-a") === "after reload", "edit saved after reload");
  await again.unmount();
});

void test("a short agent turn that writes the setup leaves no conflict", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "A setup");
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  assert.equal(page.now.draft.lock, "edit");
  // The agent saves the chat's draft, then its pulse writes the same value on the page.
  server.seed("chat-a", "pulse 1");
  await page.show({ chat: "chat-a", pulse: 1 });
  await settle(150);
  assert.equal(page.now.draft.conflict, false);
  assert.equal(page.now.state.task.objective, "pulse 1");
  await page.edit("mine after the turn");
  await waitFor(() => server.objective("chat-a") === "mine after the turn", "edit saved");
  assert.equal(page.now.draft.conflict, false);
  await page.unmount();
});

void test("a closing page sends its last edit at once, also while a save waits for its answer", async () => {
  const server = new FakeServer();
  const page = await mount(server, "chat-a", { timing: { ...FAST, callTimeoutMs: 10_000 } });
  await waitFor(() => page.now.draft.synced, "synced");
  server.holdNextAnswer = true;
  await page.edit("first");
  await waitFor(() => server.objective("chat-a") === "first", "first save landed");
  await page.edit("on close");
  await React.act(async () => {
    window.dispatchEvent(new window.Event("pagehide"));
  });
  await waitFor(() => server.objective("chat-a") === "on close", "pagehide save landed", 500);
  assert.deepEqual(server.puts.at(-1), { chat: "chat-a", objective: "on close", keepalive: true });
  server.release();
  // The page did not close (a back-forward cache): later saves go on without a conflict.
  await page.edit("after return");
  await waitFor(() => server.objective("chat-a") === "after return", "next edit saved");
  assert.equal(page.now.draft.conflict, false);
  await page.unmount();
});

void test("the delete after a launch takes over another tab's lease", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "launched");
  server.holder.set("chat-a", "page-other");
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  assert.equal(page.now.draft.lock, "other");
  await React.act(async () => page.now.draft.remove());
  await waitFor(() => server.row("chat-a").draft === null, "draft deleted");
  await page.unmount();
});

void test("the delete after a launch reads again when a save lands first", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "launched");
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  server.saveBeforeDelete = "late save";
  await React.act(async () => page.now.draft.remove());
  await waitFor(() => server.row("chat-a").draft === null, "draft deleted");
  await page.unmount();
});

void test("the delete after a launch lands after the page unmounts, once the agent's lease ends", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "launched");
  server.holder.set("chat-a", AGENT);
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  await React.act(async () => {
    assert.equal(await page.now.draft.prepareLaunch(), "ready");
  });
  await React.act(async () => page.now.draft.remove(true));
  await waitFor(() => server.deletes > 0, "first delete try");
  // The launch moves the page on, then the agent's turn ends.
  await page.unmount();
  server.holder.delete("chat-a");
  await waitFor(() => server.row("chat-a").draft === null, "draft deleted after unmount");
});

void test("the delete after a launch keeps a newer draft that the agent saved while it waited", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "launched");
  server.holder.set("chat-a", AGENT);
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  await React.act(async () => {
    assert.equal(await page.now.draft.prepareLaunch(), "ready");
  });
  await React.act(async () => page.now.draft.remove(true));
  await waitFor(() => server.deletes > 0, "first delete try");
  await page.unmount();
  // The agent's turn writes a new setup, then ends.
  server.seed("chat-a", "agent's next setup");
  server.holder.delete("chat-a");
  await settle(100);
  assert.equal(server.objective("chat-a"), "agent's next setup");
});

void test("the delete after an agent's launch keeps a draft that the agent saved later", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "launched by the agent");
  server.holder.set("chat-a", AGENT);
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  await React.act(async () => page.now.draft.remove());
  await waitFor(() => server.deletes > 0, "first delete try");
  server.seed("chat-a", "agent's next setup");
  server.holder.delete("chat-a");
  await settle(100);
  assert.equal(server.objective("chat-a"), "agent's next setup");
  await page.unmount();
});

void test("a launch that stopped early does not keep the draft after the agent's later launch", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "first");
  // The page sends no save of its own before the agent launches.
  const page = await mount(server, "chat-a", { timing: SLOW });
  await waitFor(() => page.now.draft.synced, "synced");
  // The user's launch reads the draft, then a blocked step stops it.
  await React.act(async () => {
    assert.equal(await page.now.draft.prepareLaunch(), "ready");
  });
  // The agent saves a new setup, its pulse reloads it, and the agent launches.
  server.seed("chat-a", "pulse 1");
  await page.show({ chat: "chat-a", pulse: 1 });
  await settle(100);
  await React.act(async () => page.now.draft.remove());
  await waitFor(() => server.row("chat-a").draft === null, "draft deleted");
  await page.unmount();
});

void test("the delete after a launch removes this page's own save whose answer was lost", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "launched");
  // No retry of the lost save comes before the delete.
  const page = await mount(server, "chat-a", { timing: { ...FAST, saveRetryMs: 60_000 } });
  await waitFor(() => page.now.draft.synced, "synced");
  await React.act(async () => {
    assert.equal(await page.now.draft.prepareLaunch(), "ready");
  });
  // The save timer fires while the run starts; the save lands, its answer does not.
  server.loseNextAnswer = true;
  await page.edit("saved while the run starts");
  await waitFor(() => server.objective("chat-a") === "saved while the run starts", "save landed");
  await settle(50);
  await React.act(async () => page.now.draft.remove(true));
  await waitFor(() => server.row("chat-a").draft === null, "draft deleted");
  await page.unmount();
});

void test("the delete after a launch stops when the account changes", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "launched");
  server.holder.set("chat-a", AGENT);
  const page = await mount(server, "chat-a");
  await waitFor(() => page.now.draft.synced, "synced");
  await React.act(async () => page.now.draft.remove());
  await waitFor(() => server.deletes > 0, "first delete try");
  await page.show({ chat: null, pulse: 0, key: "other", account: "bob" });
  const tries = server.deletes;
  await settle(100);
  assert.equal(server.deletes, tries);
  await page.unmount();
});

void test("the first load tells whether the agent made the chat's setup", async () => {
  const server = new FakeServer();
  server.seed("chat-a", "agent's setup");
  const agentMade = await mount(server, "chat-a");
  await waitFor(() => agentMade.now.draft.synced, "synced");
  assert.deepEqual(agentMade.loads, [true]);
  await agentMade.edit("mine");
  await waitFor(() => server.objective("chat-a") === "mine", "edit saved");
  await agentMade.unmount();

  const pageMade = await mount(server, "chat-a");
  await waitFor(() => pageMade.now.draft.synced, "synced again");
  assert.deepEqual(pageMade.loads, [false]);
  await pageMade.unmount();
});
