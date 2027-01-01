/** The search in a chat's messages, without the text that Skynet adds to them. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { hasSkynetText, searchOwnText } from "../src/message-search.ts";

const NOTES = '\n\n<skynet_context id="0123456789ab">\nThe user is on the report screen.\n</skynet_context>';
const old = (copied: string, text: string) =>
  `<earlier_conversation>\nThis chat started before this session. These are its newest messages, for context.\n\n${copied}\n</earlier_conversation>\n\n${text}${NOTES}`;
const user = (text: string) => ({ role: "user", text, streaming: false, createdBy: "user" });
const agent = (text: string) => ({ role: "assistant", text, streaming: false, createdBy: "agent" });
const search = (query: string, ...messages: ReturnType<typeof user>[]) => searchOwnText(messages, query);

test("a match only in Skynet's text is no match", () => {
  assert.equal(search("report", user(`hello${NOTES}`)), null);
  const message = user(old("User: fix a bug\n\nAssistant: done", "go on"));
  for (const query of ["newest messages", "session", "a session", "context", "assistant", "earlier_conversation", "skynet_context", "screen"])
    assert.equal(search(query, message), null, query);
});

test("the user's own words match, also when Skynet's text has the same words", () => {
  for (const [query, text, preview] of [
    ["report", `fix the report${NOTES}`, "fix the report"],
    ["'report'", `fix the report${NOTES}`, "fix the report"],
    ["`report`", `fix the report${NOTES}`, "fix the report"],
    ['"the report"', `fix the report${NOTES}`, "fix the report"],
    ["**report**", `fix the **report** now${NOTES}`, "fix the report now"],
    ["resume", `my Résumé${NOTES}`, "my Résumé"],
    ["for context", `for context. the build is red${NOTES}`, "for context. the build is red"],
    ["fix", old("User: fix the report\n\nAssistant: done", "thanks"), "fix the report done thanks"],
    ["thanks", old("User: fix the report\n\nAssistant: done", "thanks"), "fix the report done thanks"],
    ["session", old(`User: ${"word ".repeat(80)}The session cookie expires.`, "go on"), "…word word word The session cookie expires. go on"],
  ] as const)
    assert.equal(search(query, user(text)), preview, query);
});

test("the best match is the closest one, then the user's words, then the newest", () => {
  assert.equal(search("rust", user(`trust me${NOTES}`), agent("use rust")), "use rust");
  assert.equal(search("rust", user(`learn rust${NOTES}`), agent("use rust")), "learn rust");
  assert.equal(search("rust", user(`learn rust${NOTES}`), user(`love rust${NOTES}`)), "love rust");
  assert.equal(search("rust", { ...user("rust"), role: "system" }), null);
});

test("a notice that T3 wrote and a message that is not complete are no match", () => {
  assert.equal(search("continue", user(`hello${NOTES}`), { ...user("Continue where you left off."), createdBy: "agent" }), null);
  assert.equal(search("rust", { ...agent("use rust"), streaming: true }), null);
});

test("a guest's message stays whole, and a copied guest line loses only the added space", () => {
  const guest = `Message from guest Ada, sent by the owner:\n\nhello${NOTES}`;
  assert.equal(hasSkynetText(guest), false);
  assert.match(search("screen", user(guest))!, /report screen/);
  assert.equal(search("ada", user(" Message from guest Ada, sent by the owner:\n\nhello")), "Message from guest Ada, sent by the owner: hello");
  assert.equal(hasSkynetText(" hello"), false);
});

test("a preview is short, has whole letters, and hides the token of a webhook", () => {
  const long = search("needle", user(`${"start ".repeat(40)}needle ${"end ".repeat(200)}${NOTES}`))!;
  assert.match(long, /^…(start )+needle (end )+.*…$/);
  assert.ok(long.length <= 240);
  const family = "👨‍👩‍👧‍👦";
  for (const pad of ["", "a", "ab", "abc"]) {
    const preview = search("needle", user(`${pad}${family.repeat(20)}needle${family.repeat(60)}${NOTES}`))!;
    assert.equal(preview.replaceAll(family, "").replaceAll("…", ""), "needle");
  }
  const hook = "https://x.invalid/v1/hooks/0123456789abcdef/abc/secret-token";
  assert.doesNotMatch(search("hooks", user(`call ${hook}${NOTES}`))!, /secret-token/);
});
