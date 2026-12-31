/** The skills switch, on a real server. */
import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";
import type { SkillsApi } from "../src/types.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

test("a skill goes off and on by its name", async () => {
  const { skills } = run.chat;
  assert.deepEqual(await skills.disabled(), []);
  assert.deepEqual(await skills.setEnabled("Review", false), ["Review"]);
  assert.deepEqual(await skills.setEnabled("review", false), ["Review"]);
  assert.deepEqual(await skills.disabled(), ["Review"]);
  assert.deepEqual(await skills.setEnabled("REVIEW", true), []);
  await assert.rejects(skills.setEnabled(" ", false), { code: "invalid" });
  await assert.rejects(skills.setEnabled("a\nb", false), { code: "invalid" });
});

test("two switches at once both stay", async () => {
  const { skills } = run.chat;
  await Promise.all([skills.setEnabled("one", false), skills.setEnabled("two", false)]);
  assert.deepEqual(await skills.disabled(), ["one", "two"]);
  await Promise.all([skills.setEnabled("one", true), skills.setEnabled("two", true)]);
  assert.deepEqual(await skills.disabled(), []);
});

test("one folder switches a skill itself, and follows the general switch again", async () => {
  const skills = run.chat.skills;
  const folder = mkdtempSync(join(tmpdir(), "skills-"));
  try {
    assert.deepEqual(await skills.ofFolder(folder), {});
    assert.deepEqual(await skills.setOfFolder({ folder, name: "Review", on: false }), { Review: false });
    assert.deepEqual(await skills.setOfFolder({ folder, name: "review", on: true }), { review: true });
    await Promise.all([skills.setOfFolder({ folder, name: "one", on: false }), skills.setOfFolder({ folder, name: "two", on: false })]);
    assert.deepEqual(await skills.ofFolder(folder), { review: true, one: false, two: false });
    assert.deepEqual(await skills.disabled(), [], "the general switch stays");
    for (const name of ["REVIEW", "one", "two"]) await skills.setOfFolder({ folder, name, on: null });
    assert.deepEqual(await skills.ofFolder(folder), {});
    await assert.rejects(skills.setOfFolder({ folder, name: "a\nb", on: false }), { code: "invalid" });
  } finally {
    rmSync(folder, { recursive: true, force: true });
  }
});
