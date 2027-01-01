import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { ScheduledTaskInfo } from "@/features/local-engine/types";

import { draftInput, EMPTY_DRAFT, rebaseDraft, taskDraft, type TaskDraft } from "./engine-schedule-draft.ts";

const task: ScheduledTaskInfo = {
  id: "t1",
  title: "Check",
  prompt: "Look for errors",
  enabled: true,
  folder: "/work/app",
  chatId: null,
  destination: "new_thread",
  sendMode: "queue",
  workspace: { type: "worktree", baseRef: "main", startFromOrigin: true },
  model: { account: "codex", model: "gpt" },
  permissionMode: "full-access",
  interactionMode: "default",
  gateScript: null,
  rule: { type: "fixed_time", time: "9:05", weekdays: [] },
  nextRunAt: null,
  lastRunAt: null,
  lastRunStatus: "never",
  lastRunError: null,
  createdInChatId: null,
  webhook: null,
  blocked: false,
} as ScheduledTaskInfo;
const hook: ScheduledTaskInfo = {
  ...task,
  webhook: { url: "http://127.0.0.1/h", public: false, hasSecret: true },
  rule: {
    type: "webhook",
    signature: { header: "x-sig", encoding: "hex", prefix: "" },
    maxAgeMinutes: null,
    dedupe: { replayKey: "{{headers.id}}" },
    filters: [{ path: "body.action", op: "in", value: ["opened", "closed"] }],
  },
} as ScheduledTaskInfo;

const full: TaskDraft = {
  ...EMPTY_DRAFT,
  title: " A ",
  prompt: "B",
  folder: "/work/app",
  model: { account: "codex", model: "gpt" },
};
const save = (over: Partial<TaskDraft>, saved: ScheduledTaskInfo | null = null) =>
  draftInput({ ...full, ...over }, saved, "trunk");
const input = (over: Partial<TaskDraft>, saved: ScheduledTaskInfo | null = null) => {
  const result = save(over, saved);
  assert.ok("input" in result, JSON.stringify(result));
  return result.input;
};

void describe("the draft of an engine task", () => {
  void it("makes a new task on the project's default branch", () => {
    const made = input({});
    assert.equal(made.title, "A");
    assert.equal("id" in made, false);
    assert.deepEqual(made.workspace, { type: "worktree", baseRef: "trunk", startFromOrigin: true });
    assert.deepEqual(made.rule, { type: "fixed_time", time: "09:00", weekdays: [1, 2, 3, 4, 5] });
  });

  void it("shows a saved time with no days as every day, and saves it the same", () => {
    const draft = taskDraft(task);
    assert.equal(draft.time, "09:05");
    const result = draftInput(draft, task, "trunk");
    assert.ok("input" in result);
    assert.equal(result.input.id, "t1");
    assert.deepEqual(result.input.rule, { type: "fixed_time", time: "09:05", weekdays: [0, 1, 2, 3, 4, 5, 6] });
  });

  void it("names the first thing that is wrong", () => {
    const webhook = { mode: "webhook" } as const;
    const wrong: ReadonlyArray<[Partial<TaskDraft>, string]> = [
      [{ title: " " }, "incomplete"],
      [{ model: null }, "incomplete"],
      [{ workspace: "existing_worktree" }, "checkout"],
      [{ mode: "interval", minutes: 0.5 }, "interval"],
      [{ mode: "interval", minutes: "" }, "interval"],
      [{ mode: "once", runAt: "" }, "date"],
      [{ ...webhook, maxAgeMinutes: 1441 }, "max_age"],
      [{ ...webhook, replayKey: "same" }, "replay_key"],
      [{ ...webhook, coalesceKey: "{{body.a}} {{x}}" }, "coalesce_key"],
      [{ ...webhook, coalesceWindow: 5 }, "coalesce_window"],
      [{ ...webhook, filters: [{ key: "1", path: "path", op: "exists", value: "" }] }, "filter"],
      [{ ...webhook, signed: true, signatureHeader: "a b" }, "signature_header"],
      [{ ...webhook, signed: true }, "secret"],
    ];
    for (const [over, problem] of wrong) assert.deepEqual(save(over), { problem }, JSON.stringify(over));
  });

  void it("keeps a stored secret, and leaves out what did not change", () => {
    const draft = taskDraft(hook);
    assert.equal(draft.secret, "");
    const same = draftInput(draft, hook, "trunk");
    assert.ok("input" in same);
    assert.deepEqual(same.input.rule, {
      type: "webhook",
      signature: { header: "x-sig", encoding: "hex", prefix: "" },
      maxAgeMinutes: null,
    });
    const changed = draftInput({ ...draft, secret: "new", replayKey: "" }, hook, "trunk");
    assert.ok("input" in changed && changed.input.rule.type === "webhook");
    assert.deepEqual(changed.input.rule.dedupe, {});
    assert.equal(changed.input.rule.signature?.secret, "new");
  });

  void it("follows a change from outside, and keeps what the user typed", () => {
    const base = taskDraft(task);
    const next = taskDraft({ ...task, title: "Other", prompt: "New prompt" });
    const merged = rebaseDraft(base, { ...base, title: "Mine" }, next);
    assert.equal(merged.title, "Mine");
    assert.equal(merged.prompt, "New prompt");
  });
});
