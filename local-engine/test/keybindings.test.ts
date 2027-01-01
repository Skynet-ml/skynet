/** The user's keyboard shortcuts, on a real server. */
import assert from "node:assert/strict";
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { after, before, test } from "node:test";
import { eventually } from "../fake/providers-setup.ts";
import { startTurnsChat } from "../fake/turns-chat.ts";
import type { KeyBindings } from "../src/types.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

const of = (list: KeyBindings, command: string) => list.bindings.filter((each) => each.command === command);

test("a changed shortcut keeps its default to go back to", async () => {
  const { keybindings } = run.chat;
  const first = await keybindings.list();
  assert.equal(first.broken, false);
  const [stash] = of(first, "composer.stash");
  assert.deepEqual(stash, {
    command: "composer.stash", key: "mod+s", when: "!terminalFocus", custom: false,
    condition: { type: "not", node: { type: "identifier", name: "terminalFocus" } },
  });
  const original = { command: "composer.stash", key: "mod+s", when: "!terminalFocus" };
  const changed = { ...original, key: "mod+alt+s" };

  await keybindings.set(changed, original);
  const [saved, ...rest] = of(await keybindings.list(), "composer.stash");
  assert.deepEqual(rest, []);
  assert.deepEqual(saved, { ...stash, key: "mod+alt+s", custom: true, original });

  const back = await keybindings.set(original, changed);
  assert.deepEqual(of(back, "composer.stash"), [stash]);
});

test("a change of one of two shortcuts keeps the other", async () => {
  const { keybindings } = run.chat;
  const old = { command: "chat.new", key: "mod+n", when: "!terminalFocus" };
  const list = await keybindings.set({ ...old, key: "f9" }, old);
  assert.deepEqual(of(list, "chat.new").map(({ key }) => key).sort(), ["f9", "mod+shift+o"]);
});

test("an unassigned shortcut has no keys, and a new one can be removed", async () => {
  const { keybindings } = run.chat;
  const pin = { command: "thread.pin", key: "mod+shift+p", when: "!terminalFocus" };
  const [off] = of(await keybindings.set({ ...pin, when: "false" }, pin), "thread.pin");
  assert.deepEqual(off, { ...pin, when: "false", condition: { type: "identifier", name: "false" }, custom: true, original: pin });

  const popout = { command: "thread.popout", key: "mod+alt+shift+w", when: "" };
  assert.deepEqual(of(await keybindings.set(popout), "thread.popout"), [{ ...popout, custom: true }]);
  assert.deepEqual(of(await keybindings.remove(popout), "thread.popout"), []);
});

test("the action of a project takes a shortcut, and loses it again", async () => {
  const { keybindings } = run.chat;
  const action = { command: `script.${"a".repeat(24)}.run`, key: "mod+alt+shift+j", when: "!terminalFocus" };
  const [saved] = of(await keybindings.set(action), action.command);
  assert.equal(saved?.key, action.key);
  assert.equal(saved?.custom, true);
  assert.deepEqual(of(await keybindings.remove(action), action.command), []);
});

test("each default goes to T3 and comes back as the same rule", async () => {
  const { keybindings } = run.chat;
  const stop = of(await keybindings.list(), "thread.stop")[0]!;
  const rule = { command: stop.command, key: stop.key, when: stop.when };
  assert.deepEqual(of(await keybindings.set({ ...rule, when: "false" }, rule), "thread.stop").length, 1);
  const [again] = of(await keybindings.set(rule, { ...rule, when: "false" }), "thread.stop");
  assert.deepEqual(again, stop);
});

test("keys that are no shortcut change nothing", async () => {
  const { keybindings } = run.chat;
  const before = await keybindings.list();
  await assert.rejects(keybindings.set({ command: "chat.new", key: "mod+", when: "" }), { code: "invalid" });
  await assert.rejects(keybindings.set({ command: "chat.new", key: "mod+n", when: "&&" }), { code: "invalid" });
  await assert.rejects(keybindings.set({ command: "", key: "mod+n", when: "" }), { code: "invalid" });
  await assert.rejects(keybindings.set({ command: "no.such", key: "mod+n", when: "" }));
  assert.deepEqual(await keybindings.list(), before);
});

test("a changed condition stays, also an empty one, and keeps its default to go back to", async () => {
  const { keybindings } = run.chat;
  const original = { command: "sidebar.toggle", key: "mod+b", when: of(await keybindings.list(), "sidebar.toggle")[0]!.when };
  let old = original;
  for (const when of ["!terminalFocus && isMac", "(editableFocus || terminalFocus) && !isDesktop", ""]) {
    const rule = { ...original, when };
    if (when === original.when) continue;
    await keybindings.set(rule, old);
    const [saved, ...rest] = of(await keybindings.list(), "sidebar.toggle");
    assert.deepEqual(rest, []);
    assert.equal(saved?.when, when);
    assert.equal(saved?.condition === undefined, when === "");
    assert.deepEqual(saved?.original, original);
    old = rule;
  }
  const wrong = keybindings.set({ ...original, when: "isMac &&" }, old);
  await assert.rejects(wrong);
  assert.deepEqual(of(await keybindings.set(original, old), "sidebar.toggle").map(({ custom }) => custom), [false]);
});

test("the list reads the shortcuts file again after a hand change", async () => {
  const { keybindings } = run.chat;
  const base = dirname(run.folder);
  const name = readdirSync(base, { recursive: true, encoding: "utf8" }).find((path) => path.endsWith("keybindings.json"));
  assert.ok(name, "T3 has its shortcuts file");
  const file = join(base, name);
  const rules = JSON.parse(readFileSync(file, "utf8")) as Array<Record<string, unknown>>;
  writeFileSync(file, JSON.stringify([...rules, { command: "thread.popout", key: "mod+alt+f8" }]));
  await eventually(async () => {
    const found = of(await keybindings.list(), "thread.popout").some(({ key }) => key === "mod+alt+f8");
    return found ? true : undefined;
  }, "the new shortcut");
});

test("a watch tells the shortcuts of now and each later change, also one that somebody writes in the file", async () => {
  const { keybindings } = run.chat;
  let last: KeyBindings["bindings"] | undefined;
  const stop = keybindings.watch(({ bindings }) => { last = bindings; }, assert.ifError);
  const shows = (key: string) => eventually(async () => (last?.some((one) => one.command === "thread.popout" && one.key === key) ? true : undefined), `${key} in the watch`);
  await eventually(async () => (last?.length ? true : undefined), "the first shortcuts");
  await keybindings.set({ command: "thread.popout", key: "mod+alt+f9", when: "" });
  await shows("mod+alt+f9");
  const base = dirname(run.folder);
  const file = join(base, readdirSync(base, { recursive: true, encoding: "utf8" }).find((path) => path.endsWith("keybindings.json"))!);
  writeFileSync(file, JSON.stringify([{ command: "thread.popout", key: "mod+alt+f10" }]));
  await shows("mod+alt+f10");
  stop();
  await keybindings.set({ command: "thread.popout", key: "mod+alt+f11", when: "" });
  assert.ok(!last!.some(({ key }) => key === "mod+alt+f11"), "nothing after the end");
});
