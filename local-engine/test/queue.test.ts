/** T3's own queue: another order, and a waiting message that joins the running turn. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";
import type { ChatSnapshot } from "../src/index.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

type View = Awaited<ReturnType<typeof run.open>>;
const queue = (view: View) => view.updates.flatMap((update) => (update.type === "snapshot" || update.type === "chat" ? [(update.snapshot as ChatSnapshot).queued] : [])).at(-1) ?? [];
const queued = (view: View, words: ReadonlyArray<string>) =>
  view.until(() => (queue(view).map(({ text }) => text).join() === words.map((word) => `[[say:${word}]]`).join() ? queue(view) : undefined), words.join());

test("a waiting message moves before another one and to the end", async () => {
  const view = await run.open("order");
  await view.send("[[say:first]][[sleep:4000]]");
  await view.said(/first/);
  for (const word of ["one", "two", "three"]) await view.send(`[[say:${word}]]`);
  const [one, , three] = await queued(view, ["one", "two", "three"]);
  await run.chat.turns.reorderQueued("order", three!.turnId, one!.turnId);
  await queued(view, ["three", "one", "two"]);
  await run.chat.turns.reorderQueued("order", three!.turnId);
  await queued(view, ["one", "two", "three"]);
  await assert.rejects(run.chat.turns.reorderQueued("order", "nothing"), { code: "refused" });
});

test("a waiting message of a stopped chat starts now, and the others keep waiting for theirs", async () => {
  const view = await run.open("start");
  await view.send("[[say:first]][[sleep:60000]]");
  await view.said(/first/);
  await view.send("[[say:second]]");
  await run.chat.turns.send("start", {
    messageId: "start-third",
    text: "[[say:third]][[sleep:4000]]",
    attachments: [{ name: "a.png", mimeType: "image/png", data: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64") }],
  });
  const third = await view.until(() => (queue(view)[1]?.text ? queue(view)[1] : undefined), "third");
  assert.deepEqual(third.files?.map(({ name, mimeType }) => [name, mimeType]), [["a.png", "image/png"]]);
  assert.equal(queue(view)[0]!.files, undefined);
  await run.chat.turns.stop("start");
  await view.until(() => (queue(view)[1]?.held ? true : undefined), "held");
  await view.ends(1);
  await run.chat.turns.resumeQueue("start", third.turnId);
  await view.said(/third/);
  assert.doesNotMatch(view.reply(), /second/);
  assert.deepEqual(queue(view).map(({ text }) => text), ["[[say:second]]"]);
  await assert.rejects(run.chat.turns.resumeQueue("start", third.turnId), { code: "refused" });
});

test("a waiting message reaches the CLI before the running turn would end", async () => {
  const view = await run.open("promote");
  await view.send("[[say:first]][[sleep:60000]]");
  await view.said(/first/);
  await view.send("[[say:second]]");
  const [second] = await queued(view, ["second"]);
  await run.chat.turns.promoteQueued("promote", second!.turnId);
  await view.said(/second/);
  assert.equal(queue(view).length, 0);
  await assert.rejects(run.chat.turns.promoteQueued("promote", second!.turnId), { code: "refused" });
});
