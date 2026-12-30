/** The review page of a pull request and its guide, against a fake GitHub and a fake writer. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { startFakeGitHub } from "../fake/github.ts";
import { openLocalChat, type LocalChat, type PullAddress, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

let base: string;
let github: Awaited<ReturnType<typeof startFakeGitHub>>;
let sidecar: Sidecar;
let chat: LocalChat;
let folder: string;
let pull: PullAddress;
const git = (cwd: string, ...args: string[]) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" });
const URL_OF = "https://github.com/acme/demo/pull/7";

before(async () => {
  base = makeBaseDir();
  github = await startFakeGitHub(base, sidecarOptions(base));
  folder = join(base, "demo");
  const remote = join(github.repositories, "acme", "demo.git");
  mkdirSync(folder);
  git(base, "init", "-q", "--bare", "-b", "main", remote);
  git(folder, "init", "-q", "-b", "main");
  writeFileSync(join(folder, "a.txt"), "one\n");
  git(folder, "add", ".");
  git(folder, "commit", "-qm", "base");
  git(folder, "switch", "-qc", "feature");
  writeFileSync(join(folder, "a.txt"), "two\n");
  git(folder, "commit", "-qam", "First step");
  const oid = git(folder, "rev-parse", "HEAD").trim();
  git(folder, "push", "-q", remote, "main", "feature");
  git(remote, "update-ref", "refs/pull/7/head", "feature");
  const diff = git(folder, "diff", "main", "feature");
  git(folder, "switch", "-q", "main");
  git(folder, "branch", "-qD", "feature");
  git(folder, "remote", "add", "origin", "git@github.com:acme/demo.git");
  github.reviews.pulls.push(
    { repository: "demo", number: 7, title: "Change a", author: "dana", head: "feature", oid, state: "OPEN", isDraft: false, diff, files: [{ path: "a.txt", additions: 1, deletions: 1, viewed: "UNVIEWED" }], threads: [{ id: "T_1", path: "a.txt", line: 1, resolved: false, comments: ["Why two?"] }], comments: ["Hello"] },
    { repository: "demo", number: 5, title: "Old one", author: "tester", head: "old", oid, state: "MERGED", isDraft: false, diff: "", files: [], threads: [], comments: [] },
  );
  sidecar = await startSidecar(github.options);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  await chat.threads.create({ id: "demo", folder, title: "demo", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access" });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
  github?.stop();
});

const seen = () => JSON.stringify([github.unknown, github.reviews.writes], null, 1);

test("the list has the open and the merged pull requests with their lines, and an address finds its project", async () => {
  const { pulls, failures } = await chat.pullReviews.list();
  assert.deepEqual(failures, [], seen());
  assert.deepEqual(pulls.map((item) => [item.number, item.state, item.mine, item.additions, item.checks]), [[7, "open", false, 1, "failing"], [5, "merged", true, 0, "failing"]], seen());
  pull = await chat.pullReviews.locate(`${URL_OF}/files`);
  assert.deepEqual([pull.host, pull.repository, pull.number, pull.project], ["github.com", "acme/demo", 7, pulls[0]!.project]);
  assert.equal(pulls[0]!.folder, folder);
  await assert.rejects(chat.pullReviews.locate("https://github.com/other/repo/pull/1"), { code: "not_found" });
  await assert.rejects(chat.pullReviews.locate("file:///etc/passwd"), { code: "invalid" });
});

test("one pull request has its text, checks, talk, diff and rights", async () => {
  const detail = await chat.pullReviews.get(pull);
  assert.deepEqual([detail.body, detail.canMerge, detail.verdicts], ["Why this change", true, ["comment", "approve", "request-changes"]]);
  assert.deepEqual([...detail.mergeMethods].sort(), ["merge", "squash"]);
  assert.deepEqual(detail.checks.map((check) => [check.name, check.status]).sort(), [["lint", "success"], ["tests", "failure"]]);
  assert.deepEqual(detail.events.map((event) => event.kind), ["commit", "review", "comment", "thread"]);
  assert.match(detail.patch, /-one\n\+two/);
  assert.deepEqual([detail.patchCut, detail.omitted, detail.viewed], [false, [], {}]);
  assert.ok(detail.actions.includes("close") && !detail.actions.includes("reopen"), detail.actions.join());
});

test("each change goes to the host once, with the words of the user", async () => {
  await chat.pullReviews.comment(pull, "Thanks");
  await chat.pullReviews.reply(pull, "T_1", "Because");
  await chat.pullReviews.setResolved(pull, "T_1", true);
  await chat.pullReviews.setViewed(pull, "a.txt", true);
  const { head } = await chat.pullReviews.get(pull, true);
  await chat.pullReviews.submitReview(pull, { verdict: "request-changes", body: "Not yet", head, comments: [{ path: "a.txt", kind: "added", newLine: 1, body: "Here" }] });
  const detail = await chat.pullReviews.get(pull, true);
  assert.deepEqual(detail.viewed, { "a.txt": "yes" }, seen());
  const thread = detail.events.find((event) => event.kind === "thread");
  assert.ok(thread?.kind === "thread" && thread.resolved && thread.comments.at(-1)?.body === "Because", seen());
  const said = seen();
  for (const words of ["Thanks", "Not yet", "Here", "REQUEST_CHANGES"]) assert.equal(said.split(words).length, 2, `${words}: ${said}`);
  await assert.rejects(chat.pullReviews.comment(pull, "  "), { code: "invalid" });
});

test("a guide needs the setting, reads a temporary copy and leaves nothing behind", async () => {
  assert.deepEqual(await chat.reviewGuides.settings(), { enabled: false, model: null, instructions: "" });
  await assert.rejects(chat.reviewGuides.write(pull), { code: "refused" });
  const before = git(folder, "worktree", "list");
  const refs = git(folder, "for-each-ref", "refs/heads");
  const guide = { stops: [{ title: "Start here", summary: "The value changes.", attention: { kind: "risk", note: "Check it" }, excerpts: [{ path: "a.txt", side: "new", start: 1, end: 1, caption: "" }], files: [{ path: "a.txt", note: "" }], notes: [], questions: ["Is two right?"] }] };
  writeFileSync(join(base, "guide-answer"), JSON.stringify({ type: "result", structured_output: guide }));
  assert.equal((await chat.reviewGuides.changeSettings({ enabled: true, instructions: "Be short" })).enabled, true);
  await chat.reviewGuides.write(pull);
  let state = await chat.reviewGuides.get(pull);
  for (let tries = 0; state.run?.status === "running" && tries < 100; tries++) {
    await sleep(200);
    state = await chat.reviewGuides.get(pull);
  }
  assert.equal(state.run, null, JSON.stringify(state));
  assert.deepEqual([state.guide?.head, state.guide?.stops[0]?.title, state.guide?.stops[0]?.excerpts[0]?.caption], [state.head, "Start here", null]);
  assert.match(readFileSync(join(base, "guide-prompt"), "utf8"), /Be short/);
  assert.equal(readFileSync(join(base, "guide-copy"), "utf8"), "two\n", "the writer reads the code of the pull request");
  const copy = readFileSync(join(base, "guide-folder"), "utf8").trim();
  assert.notEqual(copy, folder);
  assert.equal(existsSync(copy), false, "the copy is deleted");
  assert.deepEqual([git(folder, "worktree", "list"), git(folder, "for-each-ref", "refs/heads")], [before, refs]);

  writeFileSync(join(base, "guide-answer"), "broken");
  await chat.reviewGuides.write(pull);
  do {
    await sleep(200);
    state = await chat.reviewGuides.get(pull);
  } while (state.run?.status === "running");
  assert.equal(state.run?.status, "failed");
  assert.equal(git(folder, "worktree", "list"), before, "also after a failure");
});

test("a merge and a close reach the host", async () => {
  const { head } = await chat.pullReviews.get(pull, true);
  await chat.pullReviews.merge(pull, { method: "squash", head });
  assert.equal((await chat.pullReviews.get(pull, true)).pull.state, "merged", seen());
  assert.match(seen(), /SQUASH/);

  github.reviews.pulls.push({ ...github.reviews.pulls[0]!, number: 8, state: "OPEN" });
  const next = { ...pull, number: 8 };
  await chat.pullReviews.run(next, { action: "close", head: (await chat.pullReviews.get(next, true)).head });
  assert.equal((await chat.pullReviews.get(next, true)).pull.state, "closed", seen());
});
