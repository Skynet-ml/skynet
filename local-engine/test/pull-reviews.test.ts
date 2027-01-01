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
  const at = await chat.pullReviews.locate(`${URL_OF}/files`);
  assert.equal(at.folder, folder);
  pull = at;
  assert.deepEqual([pull.host, pull.repository, pull.number, pull.project], ["github.com", "acme/demo", 7, pulls[0]!.project]);
  assert.equal(pulls[0]!.folder, folder);
  await assert.rejects(chat.pullReviews.locate("https://github.com/other/repo/pull/1"), { code: "not_found" });
  await assert.rejects(chat.pullReviews.locate("file:///etc/passwd"), { code: "invalid" });
  assert.deepEqual({ ...(await chat.pullReviews.glance(`${URL_OF}#issuecomment-1`)), createdAt: "" }, { repository: "acme/demo", number: 7, title: "Change a", state: "open", author: "dana", createdAt: "", subject: null }, seen());
  assert.deepEqual(await chat.pullReviews.summary(URL_OF), { repository: "acme/demo", number: 7, title: "Change a", state: "open" }, seen());
  assert.equal((await chat.pullReviews.summary(URL_OF.replace(/7$/, "5"))).state, "merged", seen());
  await assert.rejects(chat.pullReviews.summary("https://github.com/other/repo/pull/1"), { code: "not_found" });
  // A link to a comment or a commit gives that one, also in the short form of GitHub.
  for (const anchor of ["discussion_r20", "r20"]) {
    const { subject } = await chat.pullReviews.glance(`${URL_OF}/files#${anchor}`);
    assert.deepEqual(subject?.kind === "comment" && [subject.author, subject.text], ["dana", "Why two?"], seen());
  }
  const { subject } = await chat.pullReviews.glance(`${URL_OF}/commits/${github.reviews.pulls[0]!.oid}`);
  assert.deepEqual(subject?.kind === "commit" && subject.oid, github.reviews.pulls[0]!.oid, seen());
  // The addresses of Bitbucket and Azure DevOps name a pull request too.
  for (const address of ["https://bitbucket.org/acme/other/pull-requests/3/diff", "https://dev.azure.com/acme/shop/_git/other/pullrequest/3?_a=files"])
    await assert.rejects(chat.pullReviews.locate(address), { code: "not_found" });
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

test("the checks alone have the state of the pull request and their result", async () => {
  const now = await chat.pullReviews.checks(pull);
  assert.deepEqual([now?.state, now?.result], ["open", "failing"], seen());
  assert.deepEqual(now?.checks.map((check) => [check.name, check.status]).sort(), [["lint", "success"], ["tests", "failure"]]);
});

test("a comment has its address and its review, and one commit has its own diff", async () => {
  const { events } = await chat.pullReviews.get(pull);
  const [remark] = events.flatMap((event) => (event.kind === "thread" ? event.comments : []));
  assert.deepEqual([remark?.url, remark?.reviewUrl], [`${URL_OF}#discussion_r20`, `${URL_OF}#pullrequestreview-2`]);
  const [commit] = events.filter((event) => event.kind === "commit");
  assert.deepEqual(await chat.pullReviews.commitPatch(pull, commit!.id).then(({ patch, patchCut }) => [/-one\n\+step/.test(patch), patchCut]), [true, false], seen());
  await assert.rejects(chat.pullReviews.commitPatch(pull, "main"), { code: "invalid" });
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

test("labels, reviewers, the title, the description and a comment change on the host", async () => {
  await chat.pullReviews.setLabel(pull, "bug", true);
  assert.deepEqual((await chat.pullReviews.labels(pull)).labels, [{ name: "bug", color: "d73a4a", applied: true }, { name: "help", color: "008672", applied: false }], seen());
  await chat.pullReviews.setLabel(pull, "bug", false);
  await chat.pullReviews.requestReviewer(pull, { id: "omer", kind: "user" }, true);
  const { reviewers } = await chat.pullReviews.reviewers(pull);
  assert.deepEqual(reviewers.filter((each) => each.requested).map((each) => each.id), ["omer"], seen());
  assert.deepEqual((await chat.pullReviews.reviewers(pull, "test")).reviewers.map((each) => each.id).includes("tester"), true);
  await chat.pullReviews.edit(pull, { title: "Change a again", body: "" });
  const comments = (await chat.pullReviews.get(pull, true)).events.flatMap((event) => (event.kind === "comment" ? [event] : []));
  assert.deepEqual(comments.map((each) => [each.author, each.editAs]), [["dana", null], ["tester", "issue-comment"]]);
  await chat.pullReviews.editComment(pull, { id: comments[1]!.id, as: comments[1]!.editAs! }, "Hello again");
  const detail = await chat.pullReviews.get(pull, true);
  assert.deepEqual([detail.pull.title, detail.body, detail.pull.labels, detail.reviewers], ["Change a again", "", [], ["omer"]], seen());
  assert.deepEqual(github.reviews.pulls[0]!.comments, ["Hello", "Hello again"]);
  await assert.rejects(chat.pullReviews.edit(pull, {}), { code: "invalid" });
  await assert.rejects(chat.pullReviews.edit(pull, { title: " " }), { code: "invalid" });
});

test("a reaction goes to the pull request or to one comment and comes off again", async () => {
  await chat.pullReviews.react(pull, { content: "heart", on: true });
  await chat.pullReviews.react(pull, { comment: "IC_0", content: "rocket", on: true });
  const detail = await chat.pullReviews.get(pull, true);
  assert.deepEqual(detail.reactions?.map((each) => [each.content, each.mine]), [["heart", true]], seen());
  assert.deepEqual(detail.events.flatMap((event) => (event.kind === "comment" ? event.reactions?.map((each) => each.content) : [])), ["rocket"]);
  await chat.pullReviews.react(pull, { content: "heart", on: false });
  assert.deepEqual((await chat.pullReviews.get(pull, true)).reactions, []);
});

test("the files of a check show as text, and HTML only after it is asked for", async () => {
  github.reviews.pulls[0]!.artifacts = [{ number: 1, name: "Notes", type: "generic", body: "**done**" }, { number: 2, name: "Page", type: "embedded_html", body: "<h1>Hi</h1>" }];
  const first = await chat.pullReviews.artifacts(pull, { page: 1, head: null });
  assert.deepEqual(first.items.map((item) => [item.number, item.name, item.markdown, item.htmlAt !== null]), [[1, "Notes", "**done**", false], [2, "Page", null, true]], seen());
  assert.equal(first.html, null);
  const { html } = await chat.pullReviews.artifacts(pull, { page: 1, head: null, html: { number: 2, at: first.items[1]!.htmlAt! } });
  assert.equal(html?.source, "<h1>Hi</h1>");
  assert.match(html.preview, /Content-Security-Policy/i);
});

test("a stack merges only up to the opened pull request, and only as it was shown", async () => {
  const oid = github.reviews.pulls[0]!.oid;
  for (const number of [21, 22]) github.reviews.pulls.push({ repository: "demo", number, title: `Layer ${number}`, author: "tester", head: `layer-${number}`, oid, state: "OPEN", isDraft: false, diff: "", files: [], threads: [], comments: [], stack: [21, 22] });
  const lower = { ...pull, number: 21 };
  const stack = await chat.pullReviews.stack(lower);
  assert.deepEqual(stack?.layers.map((layer) => [layer.number, layer.title, layer.state]), [[21, "Layer 21", "open"], [22, "Layer 22", "open"]], seen());
  assert.equal(await chat.pullReviews.stack(pull), null);
  const old = { number: stack.number, layers: stack.layers.map((layer) => ({ ...layer, head: "1".repeat(40) })) };
  await assert.rejects(chat.pullReviews.runStack(lower, { action: "merge", stack: old, method: "squash" }));
  assert.equal(github.reviews.pulls.at(-2)!.state, "OPEN");
  await chat.pullReviews.runStack(lower, { action: "merge", stack, method: "squash" });
  assert.deepEqual(github.reviews.pulls.slice(-2).map((item) => item.state), ["MERGED", "OPEN"], seen());
});

test("the filter knows the labels and authors of the hosts, also by a search", async () => {
  const { labels } = await chat.pullReviews.filterOptions({ kind: "labels" });
  assert.deepEqual(labels.map((label) => label.name), ["bug", "help"], seen());
  const { authors, labels: none } = await chat.pullReviews.filterOptions({ kind: "authors", query: "da" });
  assert.deepEqual([authors, none], [["dana"], []], seen());
  await assert.rejects(chat.pullReviews.filterOptions({ kind: "references" as never }), { code: "invalid" });
});

test("a pull request gives its lines by type and the chats that work on it", async () => {
  assert.deepEqual(await chat.pullReviews.breakdown(pull), { code: { additions: 0, deletions: 0 }, tests: { additions: 0, deletions: 0 }, mocks: { additions: 0, deletions: 0 }, generated: { additions: 0, deletions: 0 }, docs: { additions: 1, deletions: 1 } }, seen());
  await chat.pullRequests.link("demo", "https://github.com/acme/demo/pull/7");
  assert.deepEqual(await chat.pullReviews.chats(pull), [{ id: "demo", title: "demo", archived: false }], seen());
  assert.deepEqual(await chat.pullReviews.chats({ ...pull, number: 5 }), []);
});

test("a changed file gives its complete text on both sides, and never an environment file", async () => {
  assert.deepEqual(await chat.pullReviews.fileContents(pull, { change: "edited", oldPath: "a.txt", path: "a.txt" }), { before: "one\n", after: "two\n" }, seen());
  assert.match((await chat.pullReviews.omittedPatch(pull, "a.txt")).patch, /\+two/, seen());
  await assert.rejects(chat.pullReviews.fileContents(pull, { change: "edited", oldPath: "app/.env.local", path: "app/.env.local" }), { code: "invalid" });
  await assert.rejects(chat.pullReviews.omittedPatch(pull, ".env"), { code: "invalid" });
});

const HUNK = "@@ -1 +1 @@\n-one\n+two";
const changed = (filename: string, patch?: string) => ({ filename, status: "modified", additions: 1, deletions: 1, changes: 2, ...(patch ? { patch } : {}) });
/** A new pull request that GitHub does not give as one diff. */
function withoutDiff(number: number, fileList?: ReadonlyArray<object>): PullAddress {
  github.reviews.pulls.push({ repository: "demo", number, title: "Large", author: "dana", head: `large-${number}`, oid: String(number).padEnd(40, "0"), state: "OPEN", isDraft: false, diff: null, ...(fileList ? { fileList } : {}), files: [], threads: [], comments: ["Still here"] });
  return { ...pull, number };
}

test("a file that the host withholds is named with its counts, and the patch is not cut", async () => {
  const large = withoutDiff(30, [changed("a.ts", HUNK), changed("big.json"), changed("z.ts", HUNK)]);
  const detail = await chat.pullReviews.get(large);
  const omitted = [{ path: "big.json", additions: 1, deletions: 1 }];
  assert.deepEqual([detail.patchCut, detail.omitted, detail.patchMissing], [false, omitted, false], seen());
  assert.match(detail.patch, /b\/z\.ts\n@@ -1 \+1 @@\n-one\n\+two\n$/);
  const commit = await chat.pullReviews.commitPatch(large, "30".padEnd(40, "0"));
  assert.deepEqual([commit.patchCut, commit.omitted], [false, omitted], seen());
});

test("without its diff a pull request still has its text, talk and rights", async () => {
  const detail = await chat.pullReviews.get(withoutDiff(31));
  assert.deepEqual([detail.patch, detail.patchMissing, detail.body, detail.canMerge], ["", true, "Why this change", true], seen());
  assert.ok(detail.events.some((event) => event.kind === "comment" && event.body === "Still here"));
});

test("the lines of an environment file stay in the engine", async () => {
  const files = [changed("app/.env.local/a", HUNK), changed(".env.example", HUNK), changed("a.ts", HUNK)];
  const secret = withoutDiff(32, files);
  for (const { patch } of [await chat.pullReviews.get(secret), await chat.pullReviews.commitPatch(secret, "32".padEnd(40, "0"))]) {
    assert.deepEqual([patch.match(/^diff --git /gm)?.length, patch.match(/^\+two$/gm)?.length], [3, 1], patch);
  }
});
