/** An agent restyles the app with T3's theme tool, and Skynet gets the colors in its own names. */
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { openLocalChat, type AgentTheme, type LocalChat, type Sidecar } from "../src/index.ts";
import { FAKE_ACCOUNT, startTestSidecar, watch } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
let folder: string;
let turns = 0;
const seen: AgentTheme[] = [];
let stop = () => {};

before(async () => {
  const started = await startTestSidecar();
  sidecar = started.sidecar;
  folder = join(started.baseDir, "project");
  mkdirSync(folder);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  await chat.threads.create({ id: "painter", folder, title: "painter", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "full-access" });
  stop = chat.agentTheme.watch((theme) => seen.push(theme), assert.fail);
});
after(async () => {
  stop();
  await chat?.close();
  await sidecar?.stop();
});

async function setTheme(input: object): Promise<void> {
  const agent = watch(chat, "painter");
  await chat.turns.send("painter", { messageId: `m${turns}`, text: `[[t3:t3_theme_set ${Buffer.from(JSON.stringify(input)).toString("base64")}]]` });
  await agent.frame("turn_end", turns++);
  agent.stop();
}

async function themeWhen(ok: (theme: AgentTheme) => boolean): Promise<AgentTheme> {
  for (let tries = 0; ; tries++) {
    const last = seen.at(-1);
    if (last && ok(last)) return last;
    assert.ok(tries < 100, `never came: ${JSON.stringify(last)}`);
    await sleep(100);
  }
}

test("before an agent sets a look there is none", async () => {
  assert.deepEqual(await themeWhen(() => true), { setAt: "", colors: null, missing: false, appearance: "", appearanceSetAt: "" });
});

test("a published theme gives solid colors for the modes it has", async () => {
  await setTheme({ themeId: "night-tide", theme: { name: "Night tide", appearance: "dark", canvas: "#101820", accent: "#30c0a0", colors: { border: "#ffffff80" } } });
  const { colors, setAt } = await themeWhen((theme) => theme.colors !== null);
  assert.ok(setAt);
  assert.equal(colors!.label, "Night tide");
  assert.equal(colors!.light, null);
  assert.equal(colors!.dark!["--background"], "#101820");
  assert.equal(colors!.dark!["--border"], "#888c90");
  assert.ok(Object.values(colors!.dark!).every((color) => /^#[0-9a-f]{6}$/.test(color)));
});

test("a second theme takes the place of the first, with its color for code", async () => {
  await setTheme({ themeId: "night-code", theme: { name: "Night code", appearance: "dark", canvas: "#101820", accent: "#30c0a0", colors: { codeForeground: "#abcdef" } } });
  const { colors } = await themeWhen((theme) => theme.colors?.label === "Night code");
  assert.equal(colors!.dark!["--code-text"], "#abcdef");
});

test("a built-in theme, a mode and the app's own look arrive too", async () => {
  await setTheme({ themeId: "ocean", appearance: "dark" });
  const ocean = await themeWhen(({ colors, appearance }) => colors !== null && colors.label !== "Night code" && appearance === "dark");
  assert.ok(ocean.colors!.dark ?? ocean.colors!.light);
  assert.ok(ocean.appearanceSetAt);
  await setTheme({ themeId: "t3-code" });
  const stock = await themeWhen(({ colors }) => colors === null);
  assert.equal(stock.missing, false);
  assert.ok(stock.setAt > ocean.setAt);
});
