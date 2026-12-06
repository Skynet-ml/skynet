import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

import type {
  ServerSetupDraft,
  ServerSetupDraftSlot,
  SetupDraftLock,
  SetupDraftSaveMark,
} from "@/shared/lib/api";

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
const { ChatDraftSync, SETUP_DRAFT_LOCKED_CODE, chatDraftOf, chatDraftState, keepUnsent, newPageWriter } =
  await import("./setup-draft-sync.ts");

const ACCOUNT = "ada";
const AGENT = "agent:turn";

/** One server row per chat, with a revision and a 30 s edit lease, as SKY-1148 keeps it. */
class FakeServer {
  rows = new Map<string, { revision: number; draft: ServerSetupDraft | null }>();
  holder = new Map<string, string>();
  puts: { chat: string; mark: SetupDraftSaveMark }[] = [];

  row(chat: string) {
    return this.rows.get(chat) ?? { revision: 0, draft: null };
  }
  slot(chat: string, changed: boolean): ServerSetupDraftSlot {
    const { revision, draft } = this.row(chat);
    return { revision, changed, draft };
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

test("remove deletes the chat's draft at the known revision", async () => {
  const server = new FakeServer();
  const sync = new ChatDraftSync(server, "chat-1", ACCOUNT);
  await sync.save(initialWizardV2State());
  assert.equal(await sync.remove(), true);
  assert.equal(await new ChatDraftSync(server, "chat-1", ACCOUNT).load(), null);
});
