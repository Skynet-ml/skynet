/** The one check for `/logout`, with the payload of each request that carries a message to T3. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { LocalChatError } from "../src/index.ts";
import { checkSignOut, withoutSignOut } from "../src/sign-out-gate.ts";

const refused = (error: unknown) => error instanceof LocalChatError && error.code === "refused" && error.reason === "sign_out";
const MIXED = "\u00a0\ufeff \t/LOGOUT\u3000\r\n";
const requests = (text: string): Record<string, unknown> => ({
  "a message, also in a moved chat or on another computer": { type: "message.dispatch", message: { text, attachments: [] } },
  "a message with the text beside the command": { type: "message.dispatch", text },
  "a waiting message, which T3 joins with its stored files": { type: "queued-run.edit", runId: "r", text },
  "a task for another agent": { type: "delegated_task.request", task: text },
  "the first message of a new chat": { threadId: "t", initialMessage: { text, attachments: [] } },
  "a scheduled task": { name: "n", prompt: text },
});

test("every request with a sign-out as its message is refused", () => {
  for (const text of ["/logout", "\ufeff/logout", MIXED]) {
    for (const [name, request] of Object.entries(requests(text))) {
      withoutSignOut(() => assert.throws(() => checkSignOut(request), refused, name));
      assert.doesNotThrow(() => checkSignOut(request), name);
    }
  }
});

test("a sign-out with files is an ordinary message, as in T3", () => {
  withoutSignOut(() => {
    checkSignOut({ message: { text: "/logout", attachments: [{ id: "a" }] } });
    for (const request of Object.values(requests("explain /logout"))) checkSignOut(request);
  });
});

test("the check also holds for work that the request starts and does not wait for", async () => {
  const later = withoutSignOut(() => new Promise((resolve) => setTimeout(resolve, 5)).then(() => checkSignOut({ text: "/logout" })));
  await assert.rejects(later, refused);
});
