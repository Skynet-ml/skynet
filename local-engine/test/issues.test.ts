/** Issues with a fake GitHub on a Unix socket: the list with its filters, one issue, each write, and the links of a chat. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { startFakeGitHub } from "../fake/github.ts";
import { openLocalChat, type IssueQuery, type LinkedIssue, type LocalChat, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

let base: string;
let github: Awaited<ReturnType<typeof startFakeGitHub>>;
let sidecar: Sidecar;
let chat: LocalChat;
const OPEN: IssueQuery = { scope: "everyone", state: "open", sort: "updated" };

async function project(name: string) {
  const folder = join(base, name);
  mkdirSync(folder);
  execFileSync("git", ["init", "-q", "-b", "main"], { cwd: folder });
  execFileSync("git", ["remote", "add", "origin", `git@github.com:acme/${name}.git`], { cwd: folder });
  await chat.threads.create({ id: name, folder, title: `Chat ${name}`, model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access" });
}

before(async () => {
  base = makeBaseDir();
  github = await startFakeGitHub(base, sidecarOptions(base));
  sidecar = await startSidecar(github.options);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  await project("one");
  await project("two");
  github.issues.add({ repository: "one", number: 1, title: "The app crashes", body: "It stops.", labels: ["bug"], assignees: ["tester"], comments: [1, 2, 3].map((id) => ({ id: `c${id}`, author: "dana", body: `Comment ${id}`, createdAt: `2026-01-0${id}T00:00:00Z` })) });
  github.issues.add({ repository: "one", number: 2, title: "Old problem", open: false, reason: "NOT_PLANNED" });
  github.issues.add({ repository: "two", number: 3, title: "Add a color" });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
  github?.stop();
});

const titles = async (query: Partial<IssueQuery>) => (await chat.issues.list({ ...OPEN, refresh: true, ...query })).issues.map((issue) => issue.title).sort();

test("the state, the person, the words and the repository narrow the list on GitHub", async () => {
  const page = await chat.issues.list(OPEN);
  assert.deepEqual(page.issues.map((issue) => issue.title).sort(), ["Add a color", "The app crashes"], JSON.stringify([page, github.unknown]));
  assert.deepEqual(page.places.map(({ name, canCreate }) => [name, canCreate]).sort(), [["acme/one", true], ["acme/two", true]]);
  assert.equal(page.failed, 0);
  assert.deepEqual(await titles({ state: "closed" }), ["Old problem"]);
  assert.deepEqual(await titles({ scope: "assigned" }), ["The app crashes"]);
  assert.deepEqual(await titles({ query: "color" }), ["Add a color"]);
  assert.ok(github.issues.searches.some((search) => search.includes("color")), "the words go to GitHub");
  assert.deepEqual(await titles({ repository: page.places.find((place) => place.name === "acme/one")!.id, state: "all" }), ["Old problem", "The app crashes"]);
});

test("a long list continues from its cursors", async () => {
  for (let number = 100; number < 160; number++) github.issues.add({ repository: "two", number, title: `Many ${number}` });
  const first = await chat.issues.list({ ...OPEN, query: "Many", refresh: true });
  assert.equal(first.issues.length, 50);
  assert.ok(first.cursors);
  const next = await chat.issues.list({ ...OPEN, query: "Many", cursors: first.cursors });
  assert.equal(next.issues.length, 10);
  assert.equal(next.cursors, null);
  assert.equal(new Set([...first.issues, ...next.issues].map((issue) => issue.id)).size, 60);
});

test("one issue shows its text, states, people and older comments, and each write reaches GitHub", async () => {
  const crash = (await chat.issues.list({ ...OPEN, query: "crashes", refresh: true })).issues[0]!;
  assert.deepEqual([crash.key, crash.repository, crash.labels, crash.assignees], ["#1", "acme/one", [{ name: "bug", color: "#d73a4a" }], ["tester"]]);
  const detail = await chat.issues.get(crash.id);
  assert.equal(detail.body, "It stops.");
  assert.deepEqual([...detail.can].sort(), ["assignees", "comment", "edit", "labels", "react", "state"]);
  assert.deepEqual(detail.states.map(({ name, category, reason }) => [name, category, reason]), [["", "open", null], ["", "closed", "completed"], ["", "closed", "not-planned"]]);
  assert.ok(detail.states.some((state) => state.id === detail.issue.state.id));
  assert.deepEqual(detail.events.map((event) => event.kind === "comment" && event.body), ["Comment 2", "Comment 3"]);
  assert.deepEqual(detail.pulls.map(({ id, number }) => [id, number]), [["https://github.com/acme/one/pull/7", 7]]);
  const older = await chat.issues.olderComments(crash.id, detail.olderCursor!);
  assert.deepEqual([older.events.map((event) => event.kind === "comment" && event.body), older.olderCursor], [["Comment 1"], null]);
  const choices = await chat.issues.choices(crash.id);
  assert.deepEqual([choices.people, choices.labels.map((label) => label.name)], [["tester", "dana"], ["bug", "idea"]]);

  await chat.issues.edit(crash.id, { title: "The app stops", body: "New text" });
  await chat.issues.comment(crash.id, "I see it too");
  await chat.issues.setLabels(crash.id, ["idea"]);
  await chat.issues.setAssignees(crash.id, ["dana"]);
  await chat.issues.setState(crash.id, detail.states.find((state) => state.reason === "completed")!.id);
  const saved = github.issues.issues[0]!;
  assert.deepEqual([saved.title, saved.body, saved.labels, saved.assignees, saved.open, saved.reason], ["The app stops", "New text", ["idea"], ["dana"], false, "COMPLETED"]);
  const closed = await chat.issues.get(crash.id, true);
  assert.deepEqual([closed.issue.title, closed.issue.state.reason, closed.states.map((state) => state.category)], ["The app stops", "completed", ["open"]]);
  await chat.issues.setAssignees(crash.id, []);
  await chat.issues.setState(crash.id, closed.states[0]!.id);
  assert.deepEqual([saved.assignees, saved.open], [[], true]);
});

test("a reaction goes to the issue or to a comment, and goes away again", async () => {
  const saved = github.issues.add({ repository: "one", number: 9, title: "Reactions", comments: [{ id: "r1", author: "dana", body: "Same", createdAt: "2026-01-01T00:00:00Z" }], reactions: { "": { HEART: ["dana"] } } });
  const { id } = (await chat.issues.list({ ...OPEN, query: "Reactions", refresh: true })).issues[0]!;
  const read = async () => {
    const { reactions, events } = await chat.issues.get(id, true);
    return [reactions, events.map((event) => event.kind === "comment" && event.reactions)];
  };
  assert.deepEqual(await read(), [[{ content: "heart", count: 1, people: ["dana"], mine: false }], [[]]]);
  await chat.issues.react(id, { content: "heart", on: true });
  await chat.issues.react(id, { comment: "r1", content: "thumbs-up", on: true });
  assert.deepEqual(await read(), [[{ content: "heart", count: 2, people: ["dana"], mine: true }], [[{ content: "thumbs-up", count: 1, people: [], mine: true }]]]);
  await chat.issues.react(id, { content: "heart", on: false });
  assert.deepEqual(saved.reactions, { "": { HEART: ["dana"] }, r1: { THUMBS_UP: ["tester"] } });
});

test("the templates of a repository fill a new issue with its labels and people", async () => {
  github.issues.templates["two"] = {
    files: { "config.yml": "blank_issues_enabled: false\n" },
    markdown: [{ filename: "bug.md", name: "Bug", about: "Something broke", title: "Bug: ", body: "Steps", labels: ["bug"], assignees: ["dana"] }],
  };
  const { places } = await chat.issues.list(OPEN);
  const [one, two] = ["acme/one", "acme/two"].map((name) => places.find((place) => place.name === name)!.id) as [string, string];
  assert.deepEqual(await chat.issues.templates(one), { templates: [], links: [], blank: true });
  const { templates, links, blank } = await chat.issues.templates(two);
  assert.deepEqual([templates.map(({ key: _key, ...rest }) => rest), links, blank], [[{ name: "Bug", about: "Something broke", title: "Bug: ", body: "Steps", labels: ["bug"], assignees: ["dana"] }], [], false]);
  const created = await chat.issues.create({ repository: two, title: "Bug: it broke", body: "Steps", labels: templates[0]!.labels, assignees: templates[0]!.assignees });
  const { issue } = await chat.issues.get(created);
  assert.deepEqual([issue.labels.map((label) => label.name), issue.assignees], [["bug"], ["dana"]]);
});

test("a new issue gives an id that opens", async () => {
  const place = (await chat.issues.list(OPEN)).places.find((entry) => entry.name === "acme/two")!;
  const created = await chat.issues.create({ repository: place.id, title: "New one", body: "Text" });
  const { issue, body, folder } = await chat.issues.get(created);
  assert.deepEqual([issue.id, issue.title, body, folder], [created, "New one", "Text", join(base, "two")]);
  await assert.rejects(chat.issues.get("nonsense"), { code: "invalid" });
});

test("a chat links an issue, both sides show it, and the link goes away again", async () => {
  const issue = (await chat.issues.list({ ...OPEN, query: "color", refresh: true })).issues[0]!;
  const seen: Array<readonly LinkedIssue[]> = [];
  const stop = chat.issues.watchLinks("two", (links) => seen.push(links), assert.fail);
  const until = async (test: () => boolean) => {
    for (let turn = 0; turn < 100 && !test(); turn++) await new Promise((resolve) => setTimeout(resolve, 50));
    assert.ok(test(), JSON.stringify(seen));
  };
  await chat.issues.link("two", issue.id);
  await until(() => seen.at(-1)?.length === 1);
  assert.deepEqual(seen.at(-1), [{ id: issue.id, key: "#3", title: "Add a color", url: issue.url }]);
  assert.deepEqual((await chat.issues.get(issue.id, true)).chats, [{ id: "two", title: "Chat two" }]);
  assert.deepEqual((await chat.issues.states([issue.id])).map(({ id, state }) => [id, state.category]), [[issue.id, "open"]]);
  await chat.issues.unlink("two", issue.id);
  await until(() => seen.at(-1)?.length === 0);
  await assert.rejects(chat.issues.unlink("two", issue.id), { code: "not_found" });
  await assert.rejects(chat.issues.link("missing", issue.id), { code: "not_found" });
  stop();
});
