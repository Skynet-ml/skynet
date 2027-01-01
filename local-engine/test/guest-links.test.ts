/** Guest links on a real server without T3 Connect: the switch, the refusals and the commands. The state of a used link comes from a fake connection. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";
import { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import { createGuestLinks } from "../src/guest-links.ts";
import { ORCHESTRATION, WS_METHODS, id } from "../src/t3.ts";
import { LocalChatError, type GuestLinkState } from "../src/types.ts";
import { t3Dir } from "./harness.ts";

async function until(find: () => unknown, what: string): Promise<void> {
  for (let attempt = 0; attempt < 200; attempt++) {
    if (find()) return;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  assert.fail(what);
}

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

test("T3 still writes the line that the backend and the page know a guest's message by", () => {
  const decider = readFileSync(join(t3Dir, "apps/server/src/orchestration-v2/GuestShareDecider.ts"), "utf8");
  assert.match(decider, /`Message from guest \$\{[^`]+\}, sent by the owner:\\n\\n\$\{/);
});

test("the links are off until the user turns them on, and need T3 Connect", { timeout: 60_000 }, async () => {
  const { guestLinks } = run.chat;
  await run.open("shared");
  assert.deepEqual(await guestLinks.overview(), { enabled: false, links: [] });
  const states: GuestLinkState[] = [];
  const stop = guestLinks.watch("shared", (state) => states.push(state), (error) => assert.fail(error));
  await until(() => states.at(-1), "first state");
  assert.deepEqual(states, [{ enabled: false, link: null }]);
  await assert.rejects(guestLinks.create("shared"), { code: "refused", reason: "disabled" });
  await assert.rejects(guestLinks.create("nothing"), { code: "not_found" });

  await guestLinks.setEnabled(true);
  await until(() => states.at(-1)?.enabled, "on");
  assert.equal((await guestLinks.overview()).enabled, true);
  await assert.rejects(guestLinks.create("shared"), { code: "refused", reason: "connect_unavailable" });

  // T3 reads each command: it refuses a form that it does not know, and names what is missing.
  await guestLinks.close("shared", "no-link");
  await assert.rejects(guestLinks.dismiss("shared", "no-message"), /no guest link/i);
  await assert.rejects(guestLinks.send("shared", "no-message"), LocalChatError);

  await guestLinks.setEnabled(false);
  await until(() => states.at(-1)?.enabled === false, "off");
  stop();
});

test("the state shows the guest and only the messages that wait", { timeout: 60_000 }, async () => {
  await run.open("c1");
  const real = await T3Connection.connect({ httpBaseUrl: run.sidecar.httpBaseUrl, credential: run.sidecar.bootstrapToken });
  const projection = await real.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>("c1") });
  await real.close();
  const listeners = new Map<string, (item: unknown) => void>();
  let open = 0;
  const connection = {
    subscribe: (method: string, _input: unknown, onItem: (item: unknown) => void) => {
      open += 1;
      listeners.set(method, onItem);
      return () => { open -= 1; };
    },
  };
  const states: GuestLinkState[] = [];
  const stop = createGuestLinks({ connection } as unknown as Context, async () => {}).watch("c1", (state) => states.push(state), () => assert.fail());
  const settings = (guestSharingEnabled: boolean) => ({ type: "settingsUpdated", payload: { settings: { guestSharingEnabled } } });
  const config = listeners.get(WS_METHODS.subscribeServerConfig)!;
  config({ type: "snapshot", config: settings(false).payload });
  assert.equal(open, 1, "no chat stream while the links are off");

  config(settings(true));
  assert.equal(open, 2);
  const message = (name: string, status: string, more = {}) => ({ id: name, text: `text ${name}`, status, submittedAt: "2027-01-01T00:00:00.000Z", ...more });
  const guestShare = {
    id: "s1", host: "example.invalid", createdAt: "2027-01-01T00:00:00.000Z", expiresAt: "2027-01-02T00:00:00.000Z", guestName: "Guest",
    messages: [message("a", "sent"), message("b", "pending", { attachments: [{ type: "file", id: "f1", name: "notes.txt", mimeType: "text/plain", sizeBytes: 3 }] }), message("c", "dismissed")],
  };
  const thread = listeners.get(ORCHESTRATION.subscribeThread)!;
  const snapshot = (share: unknown) => ({ kind: "snapshot", snapshotSequence: 1, projection: { ...projection, thread: { ...projection.thread, guestShare: share } } });
  thread(snapshot(guestShare));
  assert.deepEqual(states.at(-1), {
    enabled: true,
    link: {
      id: "s1", guestName: "Guest", expiresAt: "2027-01-02T00:00:00.000Z",
      waiting: [{ id: "b", text: "text b", submittedAt: "2027-01-01T00:00:00.000Z", files: [{ id: "f1", name: "notes.txt", mimeType: "text/plain" }] }],
    },
  });
  thread(snapshot(null));
  assert.deepEqual(states.at(-1), { enabled: true, link: null });
  config(settings(false));
  assert.equal(open, 1, "the chat stream ends with the switch");
  assert.deepEqual(states.at(-1), { enabled: false, link: null });
  stop();
  assert.equal(open, 0);
});

test("a message of a guest goes behind the running turn, once, and only for a chat that may start a turn", async () => {
  const sent: Record<string, unknown>[] = [];
  const connection = { command: async (command: Record<string, unknown>) => void sent.push(command) };
  let refuse = false;
  const links = createGuestLinks({ connection } as unknown as Context, async () => { if (refuse) throw new LocalChatError("refused", "no"); });
  await links.send("c1", "m1");
  await links.send("c1", "m1");
  assert.equal(sent[0]!["commandId"], sent[1]!["commandId"]);
  assert.deepEqual([sent[0]!["type"], sent[0]!["guestMessageId"], sent[0]!["text"], sent[0]!["dispatchMode"]], ["message.dispatch", "m1", "", { type: "queue_after_active" }]);
  refuse = true;
  await assert.rejects(links.send("c1", "m2"), { code: "refused" });
  assert.equal(sent.length, 2);
});

test("a refusal that comes at once ends the watch with one error", () => {
  const refusal = new LocalChatError("refused", "no");
  const open = new Set<string>();
  const connection = {
    subscribe: (tag: string, _input: unknown, _onItem: unknown, onError: (error: LocalChatError) => void) => {
      open.add(tag);
      onError(refusal);
      return () => { open.delete(tag); };
    },
  };
  const errors: LocalChatError[] = [];
  const stop = createGuestLinks({ connection } as unknown as Context, async () => {}).watch("c1", () => assert.fail(), (error) => errors.push(error));
  assert.deepEqual(errors, [refusal]);
  stop();
  assert.equal(open.size, 0);
});
