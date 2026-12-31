import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { beforeEach, test } from "node:test";

const stub = (code: string) => `data:text/javascript,${encodeURIComponent(code)}`;
const stubs: Record<string, string> = {
  "./client": stub("export const engineCall = (...args) => globalThis.answer(...args);"),
  "./chats": stub(
    "export const engineHasChats = () => globalThis.engineOn; export const knownEngineChat = (id) => id === 'listed' ? {} : undefined;",
  ),
};
registerHooks({
  resolve: (specifier, context, nextResolve) =>
    stubs[specifier] ? { shortCircuit: true, url: stubs[specifier] } : nextResolve(specifier, context),
});

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { linkTitle, onLinkTitles, wantLinkTitle } = await import("./link-titles.ts");

const shared = globalThis as unknown as {
  answer: (...args: unknown[]) => Promise<unknown>;
  engineOn: boolean;
};
const settle = () => new Promise((done) => setTimeout(done, 5));
let calls: unknown[][] = [];
beforeEach(() => {
  calls = [];
  shared.engineOn = true;
  shared.answer = async (...args) => {
    calls.push(args);
    return (args[2] as string[])
      .filter((id) => id !== "gone")
      .map((chatId) => ({ chatId, title: `Title ${chatId}`, folder: "/work/app" }));
  };
});

test("the links of one moment cost one question, and an answer tells the page", async () => {
  let told = 0;
  const stop = onLinkTitles(() => told++);
  for (const id of ["old", "gone", "old", "listed", " spaced"]) wantLinkTitle(id);
  await settle();
  assert.deepEqual(calls, [["threads", "linkTitles", ["old", "gone"]]]);
  assert.equal(linkTitle("old")?.title, "Title old");
  assert.equal(linkTitle("gone"), undefined);
  assert.equal(told, 1);
  wantLinkTitle("old");
  wantLinkTitle("gone");
  await settle();
  assert.equal(calls.length, 1, "each chat is asked for once");
  stop();
});

test("without an engine nothing is asked, and a failed question can come again", async () => {
  shared.engineOn = false;
  wantLinkTitle("later");
  await settle();
  assert.equal(calls.length, 0);

  shared.engineOn = true;
  const works = shared.answer;
  shared.answer = async () => {
    throw new Error("lost");
  };
  wantLinkTitle("later");
  await settle();
  assert.equal(linkTitle("later"), undefined);
  shared.answer = works;
  wantLinkTitle("later");
  await settle();
  assert.equal(linkTitle("later")?.title, "Title later");
});
