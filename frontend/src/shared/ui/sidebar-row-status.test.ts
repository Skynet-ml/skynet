import assert from "node:assert/strict";
import { test } from "node:test";

import { chatRowStatus, mergeChatActivity, optimizationRowStatus } from "./sidebar-row-status.ts";

const idle = { question: false, busy: false, unread: false, active: false };

test("a chat row with no live fact shows its age", () => {
  assert.equal(chatRowStatus(idle), null);
});

test("a chat row shows question first, then working, then unread", () => {
  assert.equal(chatRowStatus({ ...idle, question: true, busy: true, unread: true }), "question");
  assert.equal(chatRowStatus({ ...idle, busy: true, unread: true }), "working");
  assert.equal(chatRowStatus({ ...idle, unread: true }), "unread");
});

test("the chat on view shows no unread mark, so opening a chat clears it", () => {
  assert.equal(chatRowStatus({ ...idle, unread: true, active: true }), null);
  assert.equal(chatRowStatus({ ...idle, busy: true, active: true }), "working");
  assert.equal(chatRowStatus({ ...idle, question: true, active: true }), "question");
});

test("an active optimization spins and a finished one shows its status dot", () => {
  assert.equal(optimizationRowStatus(true), "working");
  assert.equal(optimizationRowStatus(false), null);
});

test("the server marks a chat working or waiting when this tab has no live turn for it", () => {
  const merged = mergeChatActivity(
    { busy: new Set(), waiting: new Set() },
    { busy: new Set(["other-tab"]), waiting: new Set(["asks"]) },
  );
  assert.deepEqual([...merged.busy], ["other-tab"]);
  assert.deepEqual([...merged.waiting], ["asks"]);
});

test("this tab's live turn wins over an older server state for the same chat", () => {
  const merged = mergeChatActivity(
    { busy: new Set(["answered"]), waiting: new Set(["approve"]) },
    { busy: new Set(["approve"]), waiting: new Set(["answered"]) },
  );
  assert.deepEqual([...merged.busy], ["answered"]);
  assert.deepEqual([...merged.waiting], ["approve"]);
  const row = (id: string) =>
    chatRowStatus({ question: merged.waiting.has(id), busy: merged.busy.has(id), unread: true, active: false });
  assert.equal(row("answered"), "working");
  assert.equal(row("approve"), "question");
});
