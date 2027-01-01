/** The rules that one project puts in the place of the general ones, on a real server. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

test("a project follows the general rules until it has its own, and follows them again after a reset", async () => {
  const { projectRules, organise, textGeneration } = run.chat;
  const first = await projectRules.get(run.folder);
  assert.deepEqual(first.own, []);

  const own = await projectRules.change(run.folder, { set: { doneAfterDays: null, branchPrefix: "team", commitModel: null, textModel: { account: "turns_b", model: "large" } } });
  assert.deepEqual([...own.own].sort(), ["branchPrefix", "commitModel", "doneAfterDays", "textModel"]);
  assert.deepEqual([own.rules.doneAfterDays, own.rules.branchPrefix, own.rules.textModel.account], [null, "team", "turns_b"]);
  assert.equal((await organise.settings()).doneAfterDays, 7);

  // A rule that the project does not replace follows a later change of the general one.
  await textGeneration.changeRules({ titleInstructions: "Short" });
  await organise.changeSettings({ doneAfterDays: 30 });
  const later = await projectRules.get(`${run.folder}/`);
  assert.deepEqual([later.rules.titleInstructions, later.rules.doneAfterDays], ["Short", null]);

  const reset = await projectRules.change(run.folder, { reset: ["doneAfterDays", "commitModel"], set: { keepWithPullRequest: true } });
  assert.deepEqual([...reset.own].sort(), ["branchPrefix", "keepWithPullRequest", "textModel"]);
  assert.equal(reset.rules.doneAfterDays, 30);
});

test("a project has its own rules for review guides", async () => {
  const { projectRules, reviewGuides } = run.chat;
  const own = await projectRules.change(run.folder, { set: { guideModel: { account: "turns_b", model: "large" }, guideInstructions: " Skip tests " } });
  assert.deepEqual([own.rules.guideModel?.account, own.rules.guideInstructions], ["turns_b", "Skip tests"]);
  assert.equal((await reviewGuides.settings()).instructions, "");
  const reset = await projectRules.change(run.folder, { reset: ["guideModel", "guideInstructions"] });
  assert.deepEqual([reset.rules.guideModel, reset.rules.guideInstructions], [null, ""]);
});

test("the model of a project writes the titles of its chats", async () => {
  const chat = await run.open("in-project");
  await chat.send("[[say:hello]]");
  await chat.ends(1);
  await run.chat.projectRules.change(run.folder, { set: { textModel: { account: "turns_b", model: "large" } } });
  assert.equal(await run.chat.threads.regenerateTitle("in-project"), "Title by agent-b,large");
});

test("a project has its own mode, streaming, worktree rules and accounts", async () => {
  const { projectRules, chatSettings, storage, worktrees } = run.chat;
  // The model for texts would leave an account that is off.
  const general = await projectRules.change(run.folder, { reset: ["textModel"] });
  assert.equal(general.rules.accounts.turns_b, true);
  const worktreeCleanup = { ...general.rules.worktreeCleanup, keepWhen: "tracked-changes", worktreeAfterDays: 30, worktreeOnMerge: true } as const;
  const set = {
    permissionMode: "approval-required",
    responseStreaming: general.rules.responseStreaming === "turn" ? "paragraph" : "turn",
    continueAfterRestart: !general.rules.continueAfterRestart,
    startFromRemote: !general.rules.startFromRemote,
    submodules: "none",
    envMode: "worktree",
    worktreeCleanup,
  } as const;
  const names = [...Object.keys(set), "accounts"] as Array<keyof typeof set | "accounts">;
  const own = await projectRules.change(run.folder, { set: { ...set, accounts: { turns_b: false } } });
  assert.deepEqual(names.filter((name) => !own.own.includes(name)), []);
  assert.deepEqual(own.rules, { ...general.rules, ...set, accounts: { ...general.rules.accounts, turns_b: false } });
  assert.deepEqual(
    [(await chatSettings.get()).responseStreaming, (await chatSettings.get()).continueAfterRestart, (await worktrees.settings()).startFromRemote, (await worktrees.settings()).submodules, (await storage.cleanup()).worktreeAfterDays],
    [general.rules.responseStreaming, general.rules.continueAfterRestart, general.rules.startFromRemote, general.rules.submodules, null],
  );

  // A change of one account keeps the choice for the other.
  const two = await projectRules.change(run.folder, { set: { accounts: { turns_a: false } } });
  assert.deepEqual([two.rules.accounts.turns_a, two.rules.accounts.turns_b], [false, false]);

  const reset = await projectRules.change(run.folder, { reset: names });
  assert.deepEqual(reset, general);
});

test("an account that is off in the project does not work there", async () => {
  const { projectRules } = run.chat;
  const chat = await run.open("no-account");
  await projectRules.change(run.folder, { set: { accounts: { turns_a: false } } });
  try {
    await assert.rejects(chat.send("[[say:hello]]"), /disabled|turns_a/);
  } finally {
    await projectRules.change(run.folder, { reset: ["accounts"] });
  }
});

test("a wrong rule changes nothing", async () => {
  const { projectRules } = run.chat;
  const before = await projectRules.get(run.folder);
  await assert.rejects(projectRules.change(run.folder, { set: { doneAfterDays: 91 } }), { code: "invalid" });
  for (const set of [{ permissionMode: "free" }, { submodules: "some" }, { envMode: null }, { startFromRemote: 1 }, { continueAfterRestart: "yes" }, { accounts: { turns_a: "off" } }, { worktreeCleanup: { ...before.rules.worktreeCleanup, worktreeAfterDays: 0 } }])
    await assert.rejects(projectRules.change(run.folder, { set: set as never }), { code: "invalid" });
  await assert.rejects(projectRules.change(run.folder, { reset: ["other" as never] }), { code: "invalid" });
  assert.deepEqual(await projectRules.get(run.folder), before);
});
