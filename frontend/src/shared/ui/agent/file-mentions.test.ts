/** Tests for the "@path" file mention menu's matching and insertion. */

import assert from "node:assert/strict";
import test from "node:test";

import { chatHref, insertMention, matchChats, matchMentions, matchModels, matchSkills, mentionAt, pathToken } from "./file-mentions.ts";

const PATHS = ["README.md", "src/triage/classifier.py", "tests/test_classifier.py", "metric.py"];

test("mentionAt finds a mention at the start or after a space", () => {
  assert.deepEqual(mentionAt("@cla", 4), { start: 0, query: "cla" });
  assert.deepEqual(mentionAt("look at @src/tr", 15), { start: 8, query: "src/tr" });
  assert.deepEqual(mentionAt("@", 1), { start: 0, query: "" });
});

test("mentionAt ignores an email, a finished mention and a caret inside a word", () => {
  assert.equal(mentionAt("a@b", 3), null);
  assert.equal(mentionAt("@run.py ", 8), null);
  assert.equal(mentionAt("@runpy", 3), null);
});

test("matchMentions ranks file-name prefix matches first", () => {
  assert.deepEqual(matchMentions(PATHS, "test"), ["tests/test_classifier.py"]);
  assert.deepEqual(matchMentions(PATHS, "class"), [
    "src/triage/classifier.py",
    "tests/test_classifier.py",
  ]);
  assert.deepEqual(matchMentions(PATHS, "triage"), ["src/triage/classifier.py"]);
});

test("matchMentions lists everything for an empty query, up to the limit", () => {
  assert.deepEqual(matchMentions(PATHS, "", 2), ["README.md", "src/triage/classifier.py"]);
});

test("insertMention replaces the query and puts the caret after one space", () => {
  assert.deepEqual(insertMention("see @cla now", 8, 4, "src/triage/classifier.py"), {
    text: "see @src/triage/classifier.py now",
    caret: 30,
  });
});

test("matchMentions leaves out paths that a mention token cannot hold", () => {
  const paths = ["docs/my notes.md", 'docs/"notes".md', "docs/notes\n.md", "docs/notes.md"];
  assert.deepEqual(matchMentions(paths, "notes"), ["docs/notes.md", "docs/my notes.md"]);
});

test("a path with a space goes in quotes", () => {
  assert.equal(pathToken("docs/notes.md"), "@docs/notes.md");
  assert.equal(pathToken("docs/my notes.md"), '@"docs/my notes.md"');
  assert.deepEqual(insertMention("@my", 3, 0, "docs/my notes.md"), {
    text: '@"docs/my notes.md" ',
    caret: 20,
  });
});

test("a folder ranks by its own name", () => {
  assert.deepEqual(matchMentions(["src/triage/a.py", "src/triage/"], "tri"), ["src/triage/", "src/triage/a.py"]);
});

test("mentionAt finds a mention after a direction mark", () => {
  assert.deepEqual(mentionAt("\u05e9\u05dc\u05d5\u05dd \u200e@cla", 10), { start: 6, query: "cla" });
});

const SKILLS = [
  { name: "review", description: "Review the current diff." },
  { name: "code-review", description: "Find bugs." },
  { name: "deploy", description: "Ship to staging after review." },
  { name: "bad name", description: "review" },
];

test("matchSkills ranks name prefix, then name, then description matches", () => {
  assert.deepEqual(
    matchSkills(SKILLS, "rev").map((s) => s.name),
    ["review", "code-review", "deploy"],
  );
  assert.deepEqual(
    matchSkills(SKILLS, "").map((s) => s.name),
    ["review", "code-review", "deploy"],
  );
  assert.deepEqual(matchSkills(SKILLS, "zzz"), []);
  assert.equal(matchSkills(SKILLS, "", 2).length, 2);
});

const model = (value: string, name: string, source: string) => ({
  value,
  name,
  source,
  label: `${name} · ${source}`,
});
const MODELS = [
  model("claude-code/opus", "Claude Opus", "Claude Code"),
  model("claude-code/sonnet", "Claude Sonnet", "Claude Code"),
  model("claude-code/haiku", "Claude Haiku", "Claude Code"),
  model("codex-cli/gpt", "GPT-6", "Codex"),
  model("vendor/coder", "Opal Coder", "Credits"),
];
const names = (query: string, limit?: number) =>
  matchModels(MODELS, query, limit).map((m) => m.name);

test("matchModels lists the first models of every source for an empty query", () => {
  assert.deepEqual(names(""), ["Claude Opus", "Claude Sonnet", "GPT-6", "Opal Coder"]);
  assert.equal(names("", 2).length, 2);
});

test("matchModels ranks a name start, then a later word, then the source", () => {
  assert.deepEqual(names("op"), ["Opal Coder", "Claude Opus"]);
  assert.deepEqual(names("cod"), [
    "Opal Coder",
    "Claude Opus",
    "Claude Sonnet",
    "Claude Haiku",
    "GPT-6",
  ]);
  assert.deepEqual(names("codex"), ["GPT-6"]);
  assert.deepEqual(names("zzz"), []);
});

test("matchModels takes a provider and a model in one query, and only word starts", () => {
  const two = [
    model("claude-code/opus", "Claude Opus 5", "Claude Code"),
    model("opencode/opus", "Claude Opus 5", "OpenCode"),
    model("codex-cli/gpt-6", "GPT-6", "Codex"),
    model("vendor/cafe", "Café (large)", "Credits"),
  ];
  const values = (query: string) => matchModels(two, query).map((m) => m.value);
  assert.deepEqual(values("opus"), ["claude-code/opus", "opencode/opus"]);
  assert.deepEqual(values("opus:opencode"), ["opencode/opus"]);
  assert.deepEqual(values("opencode/op"), ["opencode/opus"]);
  assert.deepEqual(values("opencode-opus"), ["opencode/opus"]);
  assert.deepEqual(values("gpt-6"), ["codex-cli/gpt-6"]);
  assert.deepEqual(values("cafe"), ["vendor/cafe"]);
  assert.deepEqual(values("(lar"), ["vendor/cafe"]);
  assert.deepEqual(values("pus"), []);
  assert.deepEqual(values(":"), []);
});

test("matchChats ranks title starts first and keeps the given order", () => {
  const chats = ["Fix the login", "Login page", "Billing"].map((title, i) => ({ id: `c${i}`, title }));
  const found = (query: string, limit?: number) => matchChats(chats, query, limit).map((chat) => chat.id);
  assert.deepEqual(found("log"), ["c1", "c0"]);
  assert.deepEqual(found("", 2), ["c0", "c1"]);
  assert.deepEqual(found("zzz"), []);
  assert.equal(chatHref("a b&c"), "/chat?chat=a%20b%26c");
});
