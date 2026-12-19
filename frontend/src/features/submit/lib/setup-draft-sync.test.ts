import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

import type {
  ServerSetupDraft,
  ServerSetupDraftSlot,
  SetupDraftLock,
  SetupDraftSaveMark,
} from "@/shared/lib/api";

import type { OptimizerCatalogResponse, OptimizerChoice } from "@/shared/types/unified-run";

import type { WizardV2State } from "./wizard-v2.ts";

const srcUrl = new URL("../../../", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    if (specifier.startsWith("./") && !specifier.endsWith(".ts") && context.parentURL) {
      return { shortCircuit: true, url: new URL(`${specifier}.ts`, context.parentURL).href };
    }
    return nextResolve(specifier, context);
  },
});

const { initialWizardV2State } = await import("./wizard-v2.ts");
const { WIZARD_SESSION_KEY } = await import("./session-state.ts");
const {
  ChatDraftSync,
  SETUP_DRAFT_LOCKED_CODE,
  chatDraftOf,
  chatDraftState,
  draftReadOnly,
  fitsKeepalive,
  keepUnsent,
  newPageWriter,
  openChatDraft,
  openedDraft,
  retryDelay,
  withAgentDraftPrefs,
} = await import("./setup-draft-sync.ts");

const ACCOUNT = "ada";
const AGENT = "agent:turn";

/** One server row per chat, with a revision and a 30 s edit lease, as SKY-1148 keeps it. */
class FakeServer {
  rows = new Map<
    string,
    { revision: number; draft: ServerSetupDraft | null; mark?: SetupDraftSaveMark }
  >();
  holder = new Map<string, string>();
  puts: { chat: string; mark: SetupDraftSaveMark }[] = [];
  /** The highest count that each chat's writer sent; the server keeps max(seq, last) (SKY-1148). */
  seqs = new Map<string, number>();
  /** The next put lands, but its answer never reaches the page. */
  loseNextAnswer = false;

  row(chat: string) {
    return this.rows.get(chat) ?? { revision: 0, draft: null };
  }
  /** The slot with the page and count of the save that made it, as SKY-1148 answers. */
  slot(chat: string, changed: boolean): ServerSetupDraftSlot {
    const { revision, draft, mark } = this.row(chat);
    return { revision, changed, draft, writer: mark?.writer ?? null, seq: mark?.seq ?? null };
  }
  check(chat: string, writer: string) {
    const holder = this.holder.get(chat);
    if (holder && holder !== writer)
      throw Object.assign(new Error("locked"), { code: SETUP_DRAFT_LOCKED_CODE });
  }
  get = async (chat: string) => this.slot(chat, false);
  put = async (chat: string, draft: ServerSetupDraft, base: number, mark: SetupDraftSaveMark) => {
    this.check(chat, mark.writer);
    this.puts.push({ chat, mark });
    const row = this.row(chat);
    if (row.revision !== base) return this.slot(chat, false);
    const key = `${chat} ${mark.writer}`;
    const seq = Math.max(mark.seq, this.seqs.get(key) ?? 0);
    this.seqs.set(key, seq);
    this.rows.set(chat, { revision: row.revision + 1, draft, mark: { writer: mark.writer, seq } });
    if (this.loseNextAnswer) {
      this.loseNextAnswer = false;
      throw new Error("network");
    }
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
    const holder = this.holder.get(chat);
    const free = !holder || holder === writer || (takeOver && holder !== AGENT);
    if (free) this.holder.set(chat, writer);
    const now = this.holder.get(chat)!;
    return { held: now === writer, holder: now, agent: now === AGENT, expires_at: null };
  };
}

function named(state: WizardV2State, objective: string): WizardV2State {
  return { ...state, task: { ...state.task, objective } };
}

test("a draft body holds the wizard state and comes back from it", () => {
  const state = named(initialWizardV2State("guided"), "Shorter replies");
  const body = chatDraftOf(ACCOUNT, state, 1234.7);
  assert.equal(body.left_at, 1234);
  assert.equal(body.chat, null);
  assert.ok(body.values[WIZARD_SESSION_KEY]);
  assert.equal(chatDraftState(ACCOUNT, body)?.task.objective, "Shorter replies");
  assert.equal(chatDraftState(ACCOUNT, null), null);
});

test("a page writer id fits the server's writer pattern", () => {
  const writer = newPageWriter();
  assert.match(writer, /^[A-Za-z0-9_-]{1,64}$/);
  assert.notEqual(writer, newPageWriter());
});

test("two chats keep two different drafts", async () => {
  const server = new FakeServer();
  const one = new ChatDraftSync(server, "chat-1", ACCOUNT);
  const two = new ChatDraftSync(server, "chat-2", ACCOUNT);
  await one.renew();
  await two.renew();
  assert.equal(await one.save(named(initialWizardV2State(), "first")), "saved");
  assert.equal(await two.save(named(initialWizardV2State(), "second")), "saved");

  const again = new ChatDraftSync(server, "chat-1", ACCOUNT);
  assert.equal((await again.load())?.task.objective, "first");
  const other = new ChatDraftSync(server, "chat-2", ACCOUNT);
  assert.equal((await other.load())?.task.objective, "second");
  assert.equal(await new ChatDraftSync(server, "chat-3", ACCOUNT).load(), null);
});

test("each save names the page and counts up", async () => {
  const server = new FakeServer();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  await sync.save(named(initialWizardV2State(), "a"));
  await sync.save(named(initialWizardV2State(), "b"));
  assert.deepEqual(
    server.puts.map((p) => p.mark),
    [
      { writer: "page-a", seq: 1 },
      { writer: "page-a", seq: 2 },
    ],
  );
  assert.equal(sync.revision, 2);
});

test("a second tab is read-only until it takes over; then the first tab is read-only", async () => {
  const server = new FakeServer();
  const first = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  const second = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-b");
  assert.equal(await first.renew(), "edit");
  assert.equal(await second.renew(), "other");
  assert.equal(await second.save(named(initialWizardV2State(), "b")), "locked");
  assert.equal(server.puts.length, 0);

  assert.equal(await second.renew(true), "edit");
  assert.equal(await second.save(named(initialWizardV2State(), "b")), "saved");
  // The first tab's next save meets the lease and turns the tab read-only.
  assert.equal(await first.save(named(initialWizardV2State(), "a")), "locked");
  assert.equal(first.lock, "other");
  assert.equal(await first.renew(), "other");
});

test("an agent turn's lease shows as the agent, and no page takes it over", async () => {
  const server = new FakeServer();
  server.holder.set("chat-1", AGENT);
  const page = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  assert.equal(await page.renew(), "agent");
  assert.equal(await page.renew(true), "agent");
  server.holder.delete("chat-1");
  assert.equal(await page.renew(), "edit");
});

test("a stale save stops the saves; reload takes the newer draft and keeps the unsent field", async () => {
  const server = new FakeServer();
  const base = initialWizardV2State();
  const mine = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  await mine.save(base);
  // Another place changes the background while this page edits the objective.
  const elsewhere = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-b");
  const theirs = await elsewhere.load();
  await elsewhere.save({ ...theirs!, task: { ...theirs!.task, background: "from elsewhere" } });

  const local = named(base, "my unsent objective");
  assert.equal(await mine.save(local), "conflict");
  assert.equal(mine.stale, true);
  assert.equal(await mine.save(local), "conflict", "no save writes over the other change");
  assert.equal(server.puts.length, 3, "the second stale save sends nothing");

  const joined = await mine.reload(local);
  assert.equal(joined?.task.objective, "my unsent objective");
  assert.equal(joined?.task.background, "from elsewhere");
  assert.equal(mine.stale, false);
  assert.equal(await mine.save(joined!), "saved");
  const final = await new ChatDraftSync(server, "chat-1", ACCOUNT).load();
  assert.equal(final?.task.objective, "my unsent objective");
  assert.equal(final?.task.background, "from elsewhere");
});

test("keepUnsent keeps only the fields changed since the last save", () => {
  const sent = initialWizardV2State();
  const server = { ...sent, step: "inputs" as const, meta: { ...sent.meta, name: "server name" } };
  const local = named(sent, "local objective");
  const joined = keepUnsent(server, sent, local);
  assert.equal(joined.task.objective, "local objective");
  assert.equal(joined.meta.name, "server name");
  assert.equal(joined.step, "inputs");
  assert.deepEqual(keepUnsent(server, null, local), { ...local });
});

test("remove deletes the chat's newest draft", async () => {
  const server = new FakeServer();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT);
  await sync.save(initialWizardV2State());
  assert.equal(await sync.remove(), true);
  assert.equal(await new ChatDraftSync(server, "chat-1", ACCOUNT).load(), null);
});

test("a remove waits for the save in flight and deletes at the revision that save wrote", async () => {
  const server = new FakeServer();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  const saving = sync.save(initialWizardV2State());
  const removing = sync.remove();
  assert.equal(await saving, "saved");
  assert.equal(await removing, true);
  assert.equal(server.row("chat-1").draft, null);
});

test("a save that fires after the run started does not bring the draft back", async () => {
  const server = new FakeServer();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  await sync.save(initialWizardV2State());
  const removing = sync.remove();
  assert.equal(await sync.save(named(initialWizardV2State(), "late")), "closed");
  assert.equal(await removing, true);
  assert.equal(await new ChatDraftSync(server, "chat-1", ACCOUNT).load(), null);
  assert.equal(server.puts.length, 1);
});

test("a remove that meets the agent's lease tries again and deletes the agent's newer draft", async () => {
  const server = new FakeServer();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a", 1);
  await sync.save(initialWizardV2State());
  server.holder.set("chat-1", AGENT);
  await server.put("chat-1", chatDraftOf(ACCOUNT, named(initialWizardV2State(), "agent")), 1, {
    writer: AGENT,
    seq: 1,
  });
  const removing = sync.remove();
  await new Promise((resolve) => setTimeout(resolve, 20));
  // The agent's turn ends and frees the lease.
  server.holder.delete("chat-1");
  assert.equal(await removing, true);
  assert.equal(await new ChatDraftSync(server, "chat-1", ACCOUNT).load(), null);
});

/** A server whose given save never answers the page, and lands only when `land` runs. */
function losingServer(server: FakeServer, lostPut: number) {
  let puts = 0;
  let late: (() => Promise<unknown>) | null = null;
  const wrapped = {
    ...server,
    get: server.get,
    lock: server.lock,
    delete: server.delete,
    put: async (...args: Parameters<FakeServer["put"]>) => {
      puts += 1;
      if (puts !== lostPut) return server.put(...args);
      late = () => server.put(...args);
      throw new Error("timeout");
    },
    land: () => late!(),
  };
  return wrapped;
}

test("the delete after this page's launch removes its own lost save that lands before the delete", async () => {
  const server = new FakeServer();
  const losing = losingServer(server, 2);
  let landBeforeDelete = true;
  const calls = {
    ...losing,
    delete: async (...args: Parameters<FakeServer["delete"]>) => {
      if (landBeforeDelete) {
        landBeforeDelete = false;
        await losing.land();
      }
      return server.delete(...args);
    },
  };
  const sync = new ChatDraftSync(calls, "chat-1", ACCOUNT, "page-a");
  assert.equal(await sync.save(named(initialWizardV2State(), "first")), "saved");
  assert.equal(await sync.save(named(initialWizardV2State(), "late")), "failed");
  const launched = sync.revision;
  // The read finds the launched revision; the late save lands before the delete.
  assert.equal(await sync.remove(undefined, launched), true);
  assert.equal(server.row("chat-1").draft, null);
});

test("the delete after this page's launch keeps another client's write that lands before the delete", async () => {
  const server = new FakeServer();
  let landBeforeDelete = true;
  const calls = {
    ...server,
    get: server.get,
    lock: server.lock,
    put: server.put,
    delete: async (...args: Parameters<FakeServer["delete"]>) => {
      if (landBeforeDelete) {
        landBeforeDelete = false;
        // The page's lease ended, and the agent's turn wrote a new setup.
        server.holder.delete("chat-1");
        const base = server.row("chat-1").revision;
        await server.put(
          "chat-1",
          chatDraftOf(ACCOUNT, named(initialWizardV2State(), "new")),
          base,
          {
            writer: AGENT,
            seq: 1,
          },
        );
      }
      return server.delete(...args);
    },
  };
  const sync = new ChatDraftSync(calls, "chat-1", ACCOUNT, "page-a");
  assert.equal(await sync.save(named(initialWizardV2State(), "first")), "saved");
  assert.equal(await sync.remove(undefined, sync.revision), false);
  assert.equal(chatDraftState(ACCOUNT, server.row("chat-1").draft)?.task.objective, "new");
});

test("the first lock and load try again after a failure", async () => {
  const server = new FakeServer();
  await new ChatDraftSync(server, "chat-1", ACCOUNT).save(named(initialWizardV2State(), "kept"));
  let failures = 2;
  const flaky = {
    ...server,
    get: server.get,
    put: server.put,
    delete: server.delete,
    lock: async (chat: string, writer: string, takeOver?: boolean) => {
      if (failures-- > 0) throw new Error("offline");
      return server.lock(chat, writer, takeOver);
    },
  };
  const sync = new ChatDraftSync(flaky, "chat-1", ACCOUNT, "page-a");
  const opened = await openChatDraft(sync, new AbortController().signal, 1);
  assert.equal(opened?.lock, "edit");
  assert.equal(opened?.server?.task.objective, "kept");

  const stop = new AbortController();
  failures = Infinity;
  const pending = openChatDraft(new ChatDraftSync(flaky, "chat-2", ACCOUNT), stop.signal, 1);
  stop.abort();
  assert.equal(await pending, null);
});

test("without an edit the chat's draft wins over automatic changes made before the load", async () => {
  const server = new FakeServer();
  await new ChatDraftSync(server, "chat-1", ACCOUNT).save(
    named(initialWizardV2State(), "chat A setup"),
  );
  // The page opens chat A again; default models change the state before the load ends.
  const opened = initialWizardV2State();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  const loading = openChatDraft(sync, new AbortController().signal, 1);
  const withDefaults = { ...opened, optimizer: { ...opened.optimizer } };
  const result = await loading;
  const decided = openedDraft(result!.server, false, withDefaults, withDefaults);
  assert.equal(decided.load?.task.objective, "chat A setup");
  assert.equal(decided.saved, decided.load);
  assert.equal(server.puts.length, 1, "the page wrote nothing over the chat's draft");
});

test("a chat with no draft saves nothing until an edit", () => {
  const local = initialWizardV2State();
  const viewed = openedDraft(null, false, local, local);
  assert.equal(viewed.load, null);
  assert.equal(viewed.saved, local, "the opened state counts as saved");
  // A setup the user made before the chat existed saves over.
  assert.equal(openedDraft(null, true, local, null).saved, null);
  const server = named(local, "server");
  assert.deepEqual(openedDraft(server, true, local, null), { load: null, saved: server });
});

test("an edit during an existing chat's first load joins its draft field by field", () => {
  const clean = initialWizardV2State();
  const server = named(clean, "the chat's setup");
  server.optimizer = { ...server.optimizer, maxCostCents: 900 };
  // The agent changed one field while the load ran; the rest of the page is still blank.
  const local = { ...clean, meta: { ...clean.meta, name: "agent's name" } };
  const { load, saved } = openedDraft(server, true, local, clean);
  assert.equal(saved, server);
  assert.equal(load?.task.objective, "the chat's setup");
  assert.equal(load?.optimizer.maxCostCents, 900);
  assert.equal(load?.meta.name, "agent's name");
  // The chat had no draft: the edit saves as it is.
  assert.deepEqual(openedDraft(null, true, local, clean), { load: null, saved: null });
});

test("the setup is read-only while it loads, while another client holds the lease, and on a conflict", () => {
  assert.equal(draftReadOnly({ lock: null, conflict: false, syncing: false }), false);
  assert.equal(draftReadOnly({ lock: "edit", conflict: false, syncing: false }), false);
  assert.equal(draftReadOnly({ lock: null, conflict: false, syncing: true }), true);
  assert.equal(draftReadOnly({ lock: "other", conflict: false, syncing: false }), true);
  assert.equal(draftReadOnly({ lock: "agent", conflict: false, syncing: false }), true);
  assert.equal(draftReadOnly({ lock: "edit", conflict: true, syncing: false }), true);
});

test("a reload waits for the save in flight, so its fields count as sent", async () => {
  const server = new FakeServer();
  const keepalives: boolean[] = [];
  const put = server.put;
  let release = () => {};
  const gate = new Promise<void>((resolve) => (release = resolve));
  server.put = async (chat, draft, base, mark, keepalive = false) => {
    keepalives.push(keepalive);
    await gate;
    return put(chat, draft, base, mark);
  };
  const mine = new ChatDraftSync(server, "chat-1", ACCOUNT);
  await mine.renew();
  const edited = named(initialWizardV2State(), "in flight");
  const saving = mine.save(edited, true);
  const reloading = mine.reload(edited);
  release();
  assert.equal(await saving, "saved");
  assert.equal((await reloading)?.task.objective, "in flight");
  assert.equal(mine.sent?.task.objective, "in flight");
  assert.deepEqual(keepalives, [true]);
});

test("a failed save waits longer each try, up to the cap", () => {
  assert.equal(retryDelay(1, 1000), 1000);
  assert.equal(retryDelay(3, 1000), 4000);
  assert.equal(retryDelay(20, 1000), 30_000);
});

test("only a body that fits the keepalive limit goes with keepalive", async () => {
  assert.equal(fitsKeepalive("a".repeat(48 * 1024)), true);
  assert.equal(fitsKeepalive("a".repeat(48 * 1024 + 1)), false);
  // The limit counts UTF-8 bytes: 30 000 Hebrew letters are 60 000 bytes.
  assert.equal(fitsKeepalive("א".repeat(30_000)), false);

  const server = new FakeServer();
  const keepalives: boolean[] = [];
  const put = server.put;
  server.put = async (chat, draft, base, mark, keepalive = false) => {
    keepalives.push(keepalive);
    return put(chat, draft, base, mark);
  };
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT);
  await sync.renew();
  assert.equal(await sync.save(named(initialWizardV2State(), "small"), true), "saved");
  assert.equal(await sync.save(named(initialWizardV2State(), "x".repeat(60_000)), true), "saved");
  assert.equal(await sync.save(named(initialWizardV2State(), "normal"), false), "saved");
  assert.deepEqual(keepalives, [true, false, false]);
});

test("a hung draft call times out, so it blocks no later call", async () => {
  const server = new FakeServer();
  const hang = <T>(signal?: AbortSignal) =>
    new Promise<T>((_, reject) =>
      signal?.addEventListener("abort", () => reject(new Error("aborted"))),
    );
  let hangPut = true;
  let hangGet = 0;
  let hangLock = 1;
  let hangDelete = true;
  const slow = {
    get: (chat: string, signal?: AbortSignal) =>
      hangGet-- > 0 ? hang<ServerSetupDraftSlot>(signal) : server.get(chat),
    put: (
      chat: string,
      draft: ServerSetupDraft,
      base: number,
      mark: SetupDraftSaveMark,
      keepalive?: boolean,
      signal?: AbortSignal,
    ) => (hangPut ? hang<ServerSetupDraftSlot>(signal) : server.put(chat, draft, base, mark)),
    delete: (chat: string, revision: number, writer: string, signal?: AbortSignal) =>
      hangDelete ? hang<ServerSetupDraftSlot>(signal) : server.delete(chat, revision, writer),
    lock: (chat: string, writer: string, takeOver?: boolean, signal?: AbortSignal) =>
      hangLock-- > 0 ? hang<SetupDraftLock>(signal) : server.lock(chat, writer, takeOver),
  };
  const sync = new ChatDraftSync(slow, "chat-1", ACCOUNT, "page-a", 1, 20);
  // A hung lease call and a hung read: the open tries again and then loads.
  hangGet = 1;
  const opened = await openChatDraft(sync, new AbortController().signal, 1);
  assert.equal(opened?.lock, "edit");

  assert.equal(await sync.save(named(initialWizardV2State(), "hung")), "failed");
  hangPut = false;
  assert.equal(await sync.save(named(initialWizardV2State(), "next")), "saved");
  hangGet = 1;
  await assert.rejects(sync.reload(named(initialWizardV2State(), "next")));
  assert.equal(await sync.remove(), false, "a hung delete fails");
  hangDelete = false;
  assert.equal(await sync.remove(), true);
});

test("a save whose answer was lost but that the server took is no conflict", async () => {
  const server = new FakeServer();
  const put = server.put;
  let dropAnswer = true;
  server.put = async (chat, draft, base, mark) => {
    const slot = await put(chat, draft, base, mark);
    // The server committed, but the answer never reached the page (a timeout).
    if (dropAnswer) throw new Error("timed out");
    return slot;
  };
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  await sync.renew();
  assert.equal(await sync.save(named(initialWizardV2State(), "lost answer")), "failed");
  dropAnswer = false;
  assert.equal(await sync.save(named(initialWizardV2State(), "next")), "saved");
  assert.equal(sync.stale, false);
  assert.equal((await new ChatDraftSync(server, "chat-1", ACCOUNT).load())?.task.objective, "next");

  // Another page's newer save is still a conflict.
  const other = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-b");
  server.holder.clear();
  await other.load();
  await other.save(named(initialWizardV2State(), "other page"));
  server.holder.set("chat-1", "page-a");
  assert.equal(await sync.save(named(initialWizardV2State(), "mine")), "conflict");
});

test("a save made while a reload reads waits for the read, so no old read moves the revision back", async () => {
  const server = new FakeServer();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  await sync.renew();
  assert.equal(await sync.save(named(initialWizardV2State(), "first")), "saved");
  const get = server.get;
  let release = () => {};
  const gate = new Promise<void>((resolve) => (release = resolve));
  server.get = async (chat: string) => {
    const slot = await get(chat);
    await gate;
    return slot;
  };
  const local = named(initialWizardV2State(), "first");
  const reloading = sync.reload(local);
  // A debounced save fires while the read is on the wire.
  const saving = sync.save(named(initialWizardV2State(), "second"));
  await new Promise((resolve) => setTimeout(resolve, 10));
  release();
  await reloading;
  assert.equal(await saving, "saved");
  server.get = get;
  assert.equal(await sync.save(named(initialWizardV2State(), "third")), "saved");
  assert.equal(sync.stale, false);
});

test("a reload joins the page as it is when the read answers, so a move made meanwhile stays", async () => {
  const server = new FakeServer();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  const base = initialWizardV2State();
  assert.equal(await sync.save(base), "saved");
  // The agent saves its write; the page reads it after the write's pulse.
  const agent = new ChatDraftSync(server, "chat-1", ACCOUNT, "agent");
  await agent.save(named((await agent.load())!, "agent's objective"));
  const get = server.get;
  let release = () => {};
  const gate = new Promise<void>((resolve) => (release = resolve));
  server.get = async (chat: string) => {
    const slot = await get(chat);
    await gate;
    return slot;
  };
  let local: WizardV2State = base;
  const reloading = sync.reload(() => local);
  // The agent's Continue lands while the read is on the wire.
  local = { ...base, step: "optimizer", furthestStep: "optimizer" };
  release();
  const joined = await reloading;
  server.get = get;
  assert.equal(joined?.step, "optimizer");
  assert.equal(joined?.task.objective, "agent's objective");
});

test("a reload with no draft read or saved yet keeps the server's fields the page did not change", async () => {
  const server = new FakeServer();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-a");
  const blank = initialWizardV2State();
  assert.equal(await sync.load(), null);
  // Another writer saves the chat's first draft.
  await new ChatDraftSync(server, "chat-1", ACCOUNT, "agent").save(named(blank, "agent's setup"));
  assert.equal((await sync.reload(blank, blank))?.task.objective, "agent's setup");
});

/** A browser window with its own sessionStorage, as a tab has. */
function fakeTab(storage = new Map<string, string>()) {
  return Object.assign(new EventTarget(), {
    storage,
    sessionStorage: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => void storage.set(key, value),
      removeItem: (key: string) => void storage.delete(key),
    },
  });
}

/** A fresh copy of the module, as a new page in the tab loads it. */
let pages = 0;
async function loadPage(tab: ReturnType<typeof fakeTab>) {
  Object.assign(globalThis, { window: tab });
  pages += 1;
  return (await import(
    `${new URL("./setup-draft-sync.ts", import.meta.url).href}?page=${pages}`
  )) as typeof import("./setup-draft-sync.ts");
}

async function newPage(tab: ReturnType<typeof fakeTab>) {
  return (await loadPage(tab)).tabWriterId();
}

test("a reloaded page counts its saves on from the last page's, so its lost save is no conflict", async () => {
  const before = (globalThis as { window?: unknown }).window;
  try {
    const server = new FakeServer();
    const blank = initialWizardV2State("guided");
    const tab = fakeTab();
    const first = await loadPage(tab);
    const id = first.tabWriterId();
    const old = new first.ChatDraftSync(server, "chat-1", ACCOUNT, id);
    for (const objective of ["a", "b", "c"]) {
      assert.equal(await old.save(named(blank, objective)), "saved");
    }
    tab.dispatchEvent(new Event("pagehide"));
    const second = await loadPage(fakeTab(tab.storage));
    assert.equal(second.tabWriterId(), id);
    const sync = new second.ChatDraftSync(server, "chat-1", ACCOUNT, id);
    await sync.load();
    // The save lands, but the page never hears back.
    server.loseNextAnswer = true;
    assert.equal(await sync.save(named(blank, "lost")), "failed");
    assert.equal(await sync.save(named(blank, "next")), "saved");
    assert.equal(sync.stale, false);
  } finally {
    Object.assign(globalThis, { window: before });
  }
});

test("a tab keeps its writer id across a reload, and a duplicated tab makes its own", async () => {
  const before = (globalThis as { window?: unknown }).window;
  try {
    const tab = fakeTab();
    const id = await newPage(tab);
    assert.match(id, /^page-[A-Za-z0-9_-]+$/);
    // A tab duplicated while the page lives copies a storage with no id.
    const duplicate = fakeTab(new Map(tab.storage));
    assert.notEqual(await newPage(duplicate), id);
    // The page closes for a reload; the next page in the tab reads the id back.
    tab.dispatchEvent(new Event("pagehide"));
    assert.equal(await newPage(fakeTab(tab.storage)), id);
    // A duplicate of the reloaded tab finds no id again.
    assert.notEqual(await newPage(fakeTab(new Map(tab.storage))), id);
  } finally {
    Object.assign(globalThis, { window: before });
  }
});

test("a page back from the back-forward cache takes its id out of storage again", async () => {
  const before = (globalThis as { window?: unknown }).window;
  try {
    const tab = fakeTab();
    const id = await newPage(tab);
    tab.dispatchEvent(new Event("pagehide"));
    tab.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
    assert.notEqual(await newPage(fakeTab(new Map(tab.storage))), id);
  } finally {
    Object.assign(globalThis, { window: before });
  }
});

test("the agent's setup takes the user's level, scorer-run cap and engine", () => {
  const agent = initialWizardV2State("expert");
  const next = withAgentDraftPrefs(agent, {
    level: "standard",
    maxRuns: 40,
    engine: "gepa",
    catalog: null,
    screenLimit: { maxCostCents: 500, seen: true },
  });
  assert.equal(next.level, "standard");
  assert.equal(next.optimizer.budget.max_scorer_runs, 40);
  assert.equal(next.optimizer.choice, "gepa");
  // A cap or an engine the agent set stays; a level that did not load yet changes nothing.
  const set = {
    ...agent,
    optimizer: {
      ...agent.optimizer,
      choice: "best_of_n" as const,
      budget: { ...agent.optimizer.budget, max_scorer_runs: 7 },
    },
  };
  const kept = withAgentDraftPrefs(set, {
    level: null,
    maxRuns: 40,
    engine: "gepa",
    catalog: null,
    screenLimit: { maxCostCents: 500, seen: true },
  });
  assert.equal(kept.level, "expert");
  assert.equal(kept.optimizer.budget.max_scorer_runs, 7);
  assert.equal(kept.optimizer.choice, "best_of_n");
});

/** A catalog for single-case runs in which only the given engines are available. */
function catalogOf(available: readonly string[]): OptimizerCatalogResponse {
  const option = (id: OptimizerChoice) => ({
    id,
    family: id === "auto" ? ("auto" as const) : ("blackbox" as const),
    available: available.includes(id),
    needs_reflection_model: true,
    uses_feedback: false,
    supports_iteration_limit: true,
    native_proposer: false,
  });
  return {
    data_mode: "single",
    run_entry: "run.py",
    metric_signature: "",
    default: "auto",
    options: (["auto", "gepa", "best_of_n"] as const).map(option),
    auto_resolves_to: [],
    sandbox_available: true,
  };
}

test("the agent's own setup decides whether Guided keeps the Optimizer step", () => {
  const agent = {
    ...initialWizardV2State("expert"),
    step: "optimizer" as const,
    inputs: { ...initialWizardV2State("expert").inputs, mode: "single" as const },
  };
  const prefs = {
    level: "guided" as const,
    maxRuns: null,
    engine: "auto" as const,
    catalog: catalogOf(["auto", "gepa"]),
    screenLimit: { maxCostCents: 500, seen: true },
  };
  // The agent's setup has no reflection model: its Optimizer step is blocked.
  assert.equal(withAgentDraftPrefs(agent, prefs).step, "optimizer");
  const ready = {
    ...agent,
    optimizer: { ...agent.optimizer, reflectionModel: { name: "model-x" } },
  };
  assert.notEqual(withAgentDraftPrefs(ready, prefs).step, "optimizer");
  // A spending limit that the agent's setup cleared keeps the step too (SKY-450).
  const cleared = {
    ...ready,
    optimizer: { ...ready.optimizer, maxCostCents: null, budgetUncapped: false, limitSet: true },
  };
  const emptyScreen = { ...prefs, screenLimit: { maxCostCents: null, seen: true } };
  assert.equal(withAgentDraftPrefs(cleared, emptyScreen).step, "optimizer");
});

test("a capped agent setup with no limit keeps the screen's limit, as the screen judges it", () => {
  const base = initialWizardV2State("expert");
  const agent = {
    ...base,
    step: "optimizer" as const,
    furthestStep: "metric" as const,
    inputs: { ...base.inputs, mode: "single" as const },
    optimizer: {
      ...base.optimizer,
      reflectionModel: { name: "model-x" },
      maxCostCents: null,
      budgetUncapped: false,
    },
  };
  const prefs = {
    level: "guided" as const,
    maxRuns: null,
    engine: "auto" as const,
    catalog: catalogOf(["auto"]),
    screenLimit: { maxCostCents: 500, seen: true },
  };
  // restoreSavedLimit keeps the screen's 500, so the screen sees no cleared limit.
  assert.notEqual(withAgentDraftPrefs(agent, prefs).step, "optimizer");
  // With no limit on the screen either, the limit is cleared, and the step stays.
  const empty = { ...prefs, screenLimit: { maxCostCents: null, seen: true } };
  assert.equal(withAgentDraftPrefs(agent, empty).step, "optimizer");
  // "No limit" in the draft is never a cleared limit.
  const uncapped = { ...agent, optimizer: { ...agent.optimizer, budgetUncapped: true } };
  assert.notEqual(withAgentDraftPrefs(uncapped, empty).step, "optimizer");
});

test("the limit check lays out the user's Guided steps, not the agent's level", () => {
  const base = initialWizardV2State("expert");
  const agent = {
    ...base,
    step: "optimizer" as const,
    furthestStep: "metric" as const,
    inputs: { ...base.inputs, mode: "single" as const },
    optimizer: {
      ...base.optimizer,
      reflectionModel: { name: "model-x" },
      maxCostCents: null,
      budgetUncapped: false,
    },
  };
  const prefs = {
    level: "guided" as const,
    maxRuns: null,
    engine: "auto" as const,
    catalog: catalogOf(["auto"]),
    screenLimit: { maxCostCents: null, seen: false },
  };
  // Guided hides a ready Optimizer step, so the step is not "past" it, and no limit was cleared.
  assert.notEqual(withAgentDraftPrefs(agent, prefs).step, "optimizer");
});

test("an engine the catalog marks unavailable, or no catalog yet, keeps the Optimizer step", () => {
  const base = initialWizardV2State("expert");
  const agent = {
    ...base,
    step: "optimizer" as const,
    inputs: { ...base.inputs, mode: "single" as const },
    optimizer: { ...base.optimizer, choice: "gepa" as const, reflectionModel: { name: "model-x" } },
  };
  const prefs = {
    level: "guided" as const,
    maxRuns: null,
    engine: "auto" as const,
    catalog: catalogOf(["auto", "gepa"]),
    screenLimit: { maxCostCents: 500, seen: true },
  };
  assert.notEqual(withAgentDraftPrefs(agent, prefs).step, "optimizer");
  const unavailable = { ...prefs, catalog: catalogOf(["auto"]) };
  assert.equal(withAgentDraftPrefs(agent, unavailable).step, "optimizer");
  // The catalog did not load yet, so the page cannot tell that the engine is available.
  assert.equal(withAgentDraftPrefs(agent, { ...prefs, catalog: null }).step, "optimizer");
  const otherMode = {
    ...prefs,
    catalog: { ...catalogOf(["auto", "gepa"]), data_mode: "dataset" as const },
  };
  assert.equal(withAgentDraftPrefs(agent, otherMode).step, "optimizer");
});

test("a closing page's save goes out at once on the revision of the save in flight", async () => {
  const server = new FakeServer();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT, "page-close");
  await sync.renew();
  const put = server.put;
  let release = () => {};
  const gate = new Promise<void>((resolve) => (release = resolve));
  server.put = async (...args: Parameters<FakeServer["put"]>) => {
    const slot = await put(...args);
    if (args[3].seq === 1) await gate;
    return slot;
  };
  const first = sync.save(named(initialWizardV2State(), "first"));
  await new Promise((resolve) => setTimeout(resolve, 5));
  sync.sendNow(named(initialWizardV2State(), "on close"));
  await new Promise((resolve) => setTimeout(resolve, 5));
  assert.equal(
    (await new ChatDraftSync(server, "chat-1", ACCOUNT).load())?.task.objective,
    "on close",
  );
  release();
  assert.equal(await first, "saved");
  server.put = put;
  // The page lives on: its next save adopts its own closing save, with no conflict.
  assert.equal(await sync.save(named(initialWizardV2State(), "after")), "saved");
  assert.equal(
    (await new ChatDraftSync(server, "chat-1", ACCOUNT).load())?.task.objective,
    "after",
  );
});
