/**
 * Run by hand only, see docs/IMPORT_OLD_CHATS.md: it starts the real CLI that you name and sends one message.
 * node fake/import-hand-check.ts <claudeAgent|codex> <path of the CLI> <config home of the test account> <folder> <session id> [model]
 */
import { randomUUID } from "node:crypto";
import { mkdtempSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { openLocalChat, startSidecar } from "../src/index.ts";
import { WS_METHODS } from "../src/t3.ts";
import { T3Connection } from "../src/connection.ts";
import { t3Dir } from "../test/harness.ts";

const [driver, binaryPath, homePath, folderArgument, sessionId, modelArgument] = process.argv.slice(2);
if ((driver !== "claudeAgent" && driver !== "codex") || !binaryPath || !homePath || !folderArgument || !sessionId) throw new Error("Usage: see the top of this file.");
const folder = realpathSync(folderArgument);
const other = driver === "codex" ? "claudeAgent" : "codex";
const baseDir = mkdtempSync(join(realpathSync(tmpdir()), "t3-hand-check-"));
const sidecar = await startSidecar({
  entry: join(t3Dir, "apps/server/dist/bin.mjs"),
  baseDir,
  nodePath: process.execPath,
  env: Object.fromEntries(Object.entries(process.env).filter((entry): entry is [string, string] => entry[1] !== undefined)),
  initialSettings: {
    providerInstances: { [other]: { driver: other, enabled: false }, [driver]: { driver, enabled: true, config: { binaryPath, homePath } } },
  },
});
try {
  let model = modelArgument;
  if (!model) {
    const connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
    const { providers } = await connection.call(WS_METHODS.serverGetConfig, {});
    model = providers.find((provider) => provider.instanceId === driver)?.models[0]?.slug;
    await connection.close();
  }
  if (!model) throw new Error("T3 shows no model. Give the model as the last argument.");
  const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  try {
    const id = `hand-check-${randomUUID()}`;
    await chat.threads.create({ id, folder, title: "Hand check", model: { account: driver, model }, permissionMode: "approval-required", resume: { sessionId } });
    console.log("chat", id, "model", model, "mode", (await chat.threads.get(id)).chat.permissionMode);
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("No end of the turn after 3 minutes.")), 180_000);
      let sent = false;
      const stop = chat.stream.open(id, (update) => {
        if (update.type === "error") reject(update.error);
        if (update.type === "snapshot" && !sent) {
          sent = true;
          chat.turns.send(id, { messageId: randomUUID(), text: "Which code word did I give you before? Answer with the word only. Use no tools." }).catch(reject);
        }
        if (update.type === "frame" && update.frame.event === "turn_end") {
          clearTimeout(timer);
          stop();
          resolve();
        }
      });
    });
    for (const message of (await chat.threads.get(id)).messages) console.log(JSON.stringify(message));
  } finally {
    await chat.close();
  }
} finally {
  await sidecar.stop();
  rmSync(baseDir, { recursive: true, force: true });
}
