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
