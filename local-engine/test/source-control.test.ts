/** The services that keep repositories, a new repository for a folder, the merge method, and a pull of a repository inside the folder. The GitHub is a fake. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { delimiter, dirname, join } from "node:path";
import { after, before, test } from "node:test";
import { startFakeGitHub } from "../fake/github.ts";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

let base: string;
let github: Awaited<ReturnType<typeof startFakeGitHub>>;
let sidecar: Sidecar;
let chat: LocalChat;
const git = (cwd: string, ...args: string[]) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd, encoding: "utf8" });

function makeRepository(folder: string) {
  mkdirSync(folder, { recursive: true });
  git(folder, "init", "-q", "-b", "main");
  writeFileSync(join(folder, "a.txt"), "one\n");
  git(folder, "add", ".");
  git(folder, "commit", "-qm", "base");
}
async function open(id: string, folder: string) {
  await chat.threads.create({ id, folder, title: id, model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access" });
}

before(async () => {
  base = makeBaseDir();
  github = await startFakeGitHub(base, sidecarOptions(base));
  mkdirSync(join(github.repositories, "acme"));
  // Only the fake gh and the tools of the system: a real CLI of another service must not start.
  const path = [join(base, "bin"), dirname(process.execPath), "/usr/bin", "/bin"].join(delimiter);
  sidecar = await startSidecar({ ...github.options, env: { ...github.options.env, PATH: path } });
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
  github?.stop();
});

test("the services show what is installed and who is signed in", async () => {
  const { tools, hosts } = await chat.sourceControl.discover();
  assert.equal(tools.find((tool) => tool.kind === "git")?.available, true);
  const service = hosts.find((host) => host.kind === "github")!;
  assert.deepEqual([service.available, service.signedIn, service.accounts], [true, true, [{ host: "github.com", account: "tester", active: true }]]);
  const missing = hosts.find((host) => host.kind === "gitlab")!;
  assert.deepEqual([missing.available, missing.accounts], [false, []]);
});

test("the user chooses which services show", async () => {
  const offered = async () => (await chat.sourceControl.discover()).hosts.filter((host) => host.offered).map((host) => host.kind);
  assert.deepEqual(await offered(), ["github"]);
  await chat.sourceControl.setOffered({ kind: "gitlab", on: true });
  await chat.sourceControl.setOffered({ kind: "github", on: false });
  assert.deepEqual(await offered(), ["gitlab"]);
  await chat.sourceControl.setOffered({ kind: "github", on: true });
  await assert.rejects(chat.sourceControl.setOffered({ kind: "Git Hub", on: true }), { code: "invalid" });
});

/** Runs with a gh that knows these accounts. */
async function withAccounts(hosts: Record<string, readonly object[]>, run: () => Promise<void>) {
  const gh = join(base, "bin", "gh");
  const before = readFileSync(gh, "utf8");
  writeFileSync(gh, before.replace(/echo '\{"hosts".*?\}'/, `echo '${JSON.stringify({ hosts })}'`));
  try {
    await run();
  } finally {
    writeFileSync(gh, before);
  }
}
const known = (host: string, login: string, active: boolean, state = "success") => ({ state, active, host, login });
const choices = async () => (await chat.sourceControl.discover()).hosts.find((host) => host.kind === "github")!.choices;

test("a host with two accounts uses the one that the user chooses, and the other hosts keep theirs", async () => {
  const hosts = { "github.com": [known("github.com", "tester", true), known("github.com", "work", false)], "git.acme.test": [known("git.acme.test", "a", true), known("git.acme.test", "b", false)] };
  const chosen = async () => (await choices()).map(({ host, account }) => [host, account]).sort();
  await withAccounts(hosts, async () => {
    assert.deepEqual(await chosen(), [["git.acme.test", null], ["github.com", null]]);
    await chat.sourceControl.setAccount({ kind: "github", host: "git.acme.test", account: "b" });
    await chat.sourceControl.setAccount({ kind: "github", host: "GitHub.com", account: "work" });
    assert.deepEqual(await chosen(), [["git.acme.test", "b"], ["github.com", "work"]]);
    await chat.sourceControl.setAccount({ kind: "github", host: "github.com", account: null });
    assert.deepEqual(await chosen(), [["git.acme.test", "b"], ["github.com", null]]);
    await assert.rejects(chat.sourceControl.setAccount({ kind: "gitlab", host: "gitlab.com", account: "x" }), { code: "invalid" });
    await chat.sourceControl.setAccount({ kind: "github", host: "git.acme.test", account: null });
  });
});

test("a folder becomes a new repository with its commits", async () => {
  const folder = join(base, "fresh");
  makeRepository(folder);
  await open("fresh", folder);
  const host = await chat.sourceControl.publishHost("fresh", "github");
  const made = await chat.sourceControl.publish("fresh", { kind: "github", name: "acme/fresh", visibility: "private", host });
  assert.deepEqual([made.url, made.pushed, made.branch], ["https://github.com/acme/fresh", true, "main"], JSON.stringify(github.unknown));
  assert.equal(git(join(github.repositories, "acme", "fresh.git"), "rev-parse", "main"), git(folder, "rev-parse", "main"));
  await assert.rejects(chat.sourceControl.publish("fresh", { kind: "github", name: "fresh", visibility: "private", host: null }), { code: "invalid" });
});

test("an owner and a repository can use another account than their host, and a host can be off", async () => {
  const folder = join(base, "ruled");
  makeRepository(folder);
  git(folder, "remote", "add", "origin", "https://github.com/acme/ruled.git");
  await open("ruled", folder);
  const only = async () => (await choices()).find((each) => each.host === "github.com")!;
  const both = [known("github.com", "tester", true), known("github.com", "work", false), known("github.com", "old", false, "error")];
  const place = { kind: "github", host: "github.com" };
  const owner = { kind: "owner", name: "acme" } as const;
  const repository = { kind: "repository", name: "acme/ruled" } as const;
  await withAccounts({ "github.com": both }, async () => {
    const first = await only();
    assert.deepEqual([first.on, first.accounts, first.broken, first.rules], [true, ["tester", "work"], ["old"], []]);
    assert.deepEqual(first.newRules.map(({ kind, name }) => [kind, name]), [["owner", "acme"], ["repository", "acme/ruled"]]);
    await chat.sourceControl.setAccount({ ...place, account: "tester" });
    await chat.sourceControl.setAccount({ ...place, account: "work", rule: owner });
    await chat.sourceControl.setAccount({ ...place, account: "tester", rule: repository });
    await chat.sourceControl.setHostOn({ ...place, on: false });
    const changed = await only();
    assert.deepEqual([changed.on, changed.account, changed.newRules], [false, "tester", []]);
    assert.deepEqual(changed.rules, [{ ...owner, account: "work" }, { ...repository, account: "tester" }]);
    await chat.sourceControl.setAccount({ ...place, account: null, rule: owner });
    await chat.sourceControl.setHostOn({ ...place, on: true });
    const last = await only();
    assert.deepEqual([last.on, last.account, last.rules], [true, "tester", [{ ...repository, account: "tester" }]]);
    await assert.rejects(chat.sourceControl.setAccount({ ...place, account: "work", rule: { kind: "owner", name: "a/b" } }), { code: "invalid" });
  });
  // The chosen account is signed out: the choice and the rule stay, so the user can see and remove them.
  await withAccounts({ "github.com": [known("github.com", "work", true)] }, async () => {
    const gone = await only();
    assert.deepEqual([gone.account, gone.accounts, gone.rules, gone.newRules], ["tester", ["work"], [{ ...repository, account: "tester" }], []]);
  });
  await chat.sourceControl.setAccount({ ...place, account: null, rule: repository });
  await chat.sourceControl.setAccount({ ...place, account: null });
});

test("a project has its own merge method until it follows the general one again", async () => {
  const { project } = (await chat.pullReviews.locate("https://github.com/acme/fresh/pull/1", "fresh"))!;
  assert.deepEqual(await chat.sourceControl.mergeMethod(project), { general: null, own: null });
  await chat.sourceControl.setMergeMethod({ method: "squash" });
  await chat.sourceControl.setMergeMethod({ project, method: "rebase" });
  assert.deepEqual(await chat.sourceControl.mergeMethod(project), { general: "squash", own: "rebase" });
  await chat.sourceControl.setMergeMethod({ project, method: null });
  assert.deepEqual(await chat.sourceControl.mergeMethod(project), { general: "squash", own: null });
});

test("a repository inside the folder gets the new commits of its own remote", async () => {
  const folder = join(base, "outer");
  makeRepository(folder);
  const nested = join(folder, "packages", "inner");
  makeRepository(nested);
  const remote = join(base, "inner.git");
  git(base, "clone", "-q", "--bare", nested, remote);
  git(nested, "remote", "add", "origin", remote);
  git(nested, "fetch", "-q");
  git(nested, "branch", "-q", "--set-upstream-to=origin/main");
  const other = join(base, "other");
  git(base, "clone", "-q", remote, other);
  writeFileSync(join(other, "a.txt"), "two\n");
  git(other, "commit", "-qam", "next");
  git(other, "push", "-q");
  await open("outer", folder);
  assert.equal(await chat.git.pull("outer", "packages/inner"), true);
  assert.equal(readFileSync(join(nested, "a.txt"), "utf8"), "two\n");
  await assert.rejects(chat.git.pull("outer", "../other"));
});
