/** T3's settings for every chat, on a real server. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

test("a change keeps the other settings, and T3 keeps the change", async () => {
  const { chatSettings } = run.chat;
  const first = await chatSettings.get();
  for (const idleCompaction of ["off", "beforeCacheExpires", "onReturn"] as const) {
    assert.deepEqual(await chatSettings.change({ idleCompaction }), { ...first, idleCompaction });
  }
  for (const responseStreaming of ["turn", "paragraph"] as const) {
    assert.equal((await chatSettings.change({ responseStreaming })).responseStreaming, responseStreaming);
    assert.equal((await chatSettings.get()).responseStreaming, responseStreaming);
  }
  const wanted = { permissionMode: "auto-accept-edits", idleCompaction: "off", backgroundCompaction: !first.backgroundCompaction, responseStreaming: first.responseStreaming, continueAfterRestart: !first.continueAfterRestart, agentReports: "auto" } as const;
  await chatSettings.change({ permissionMode: wanted.permissionMode, idleCompaction: wanted.idleCompaction, continueAfterRestart: wanted.continueAfterRestart, agentReports: wanted.agentReports });
  assert.deepEqual(await chatSettings.change({ backgroundCompaction: wanted.backgroundCompaction }), wanted);
  assert.deepEqual(await chatSettings.get(), wanted);
});

test("an unknown value changes nothing", async () => {
  const { chatSettings } = run.chat;
  const first = await chatSettings.get();
  for (const wrong of [{ permissionMode: "yolo" }, { idleCompaction: "sometimes" }, { backgroundCompaction: "yes" }, { responseStreaming: "words" }, { continueAfterRestart: "yes" }, { agentReports: "always" }]) {
    await assert.rejects(chatSettings.change(wrong as never), { code: "invalid" });
  }
  assert.deepEqual(await chatSettings.get(), first);
});
