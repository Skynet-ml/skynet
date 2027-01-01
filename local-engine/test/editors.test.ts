/** The editors and the help with a problem. The T3 server is a fake: a real one would start an editor or ask GitHub. */
import assert from "node:assert/strict";
import { test } from "node:test";
import type { Context } from "../src/context.ts";
import { createEditors } from "../src/editors.ts";
import { WS_METHODS } from "../src/t3.ts";
import { createTriage } from "../src/triage.ts";

function setup(remoteOpenTargets?: unknown) {
  const calls: Array<[string, unknown]> = [];
  const connection = {
    call: async (tag: string, input: unknown) => {
      calls.push([tag, input]);
      if (tag === WS_METHODS.serverGetConfig) return { availableEditors: ["zed", "file-manager", "cursor"], remoteOpenTargets };
      if (tag === WS_METHODS.serverPrepareTriage) return { prompt: "Read the playbook" };
      return undefined;
    },
  };
  const context = { connection } as unknown as Context;
  return { editors: createEditors(context), triage: createTriage(context), calls };
}

test("the list has the editors of this computer with their names", async () => {
  assert.deepEqual(await setup().editors.list(), [{ id: "cursor", name: "Cursor" }, { id: "zed", name: "Zed" }, { id: "file-manager", name: "File Manager" }]);
});

test("a folder or a file in it opens in the editor, and nothing outside it", async () => {
  const { editors, calls } = setup();
  await editors.open({ folder: "/work/app", editor: "zed" });
  await editors.open({ folder: "/work/app", editor: "cursor", file: "src/a:1.ts", line: 4 });
  assert.deepEqual(calls, [
    [WS_METHODS.shellOpenInEditor, { cwd: "/work/app", editor: "zed", position: {}, projectRoot: "/work/app" }],
    [WS_METHODS.shellOpenInEditor, { cwd: "/work/app/src/a:1.ts", editor: "cursor", position: { line: 4 }, projectRoot: "/work/app" }],
  ]);
  const wrong = [{ editor: "other" }, { folder: "app" }, { file: "../b" }, { file: "/etc/hosts" }, { file: "" }, { line: 0 }];
  for (const part of wrong) await assert.rejects(editors.open({ folder: "/work/app", editor: "zed", ...part }), { code: "invalid" });
  assert.equal(calls.length, 2);
});

test("another computer gets a VS Code link over SSH, and nothing opens here", async () => {
  const { editors, calls } = setup([{ kind: "tailscale", host: "mac.example.ts.net", username: "me" }, { kind: "mdns", host: "mac.local" }]);
  assert.equal(await editors.link({ folder: "/work/my app" }), "vscode://vscode-remote/ssh-remote+me%40mac.example.ts.net/work/my%20app?windowId=_blank");
  assert.equal(await editors.link({ folder: "/work/app", file: "src/a.ts" }), "vscode://vscode-remote/ssh-remote+me%40mac.example.ts.net/work/app/src/a.ts:1:1");
  for (const part of [{ folder: "app" }, { file: "../b" }, { file: "/etc/hosts" }, { file: "" }]) await assert.rejects(editors.link({ folder: "/work/app", ...part }), { code: "invalid" });
  assert.deepEqual([...new Set(calls.map(([tag]) => tag))], [WS_METHODS.serverGetConfig]);
});

test("without an SSH address of this computer there is no link", async () => {
  for (const targets of [undefined, []]) assert.equal(await setup(targets).editors.link({ folder: "/work/app" }), null);
});

test("the file manager only shows a file or a folder, so that no program starts", async () => {
  const { editors, calls } = setup();
  await editors.open({ folder: "/work/app", editor: "file-manager", file: "run.command" });
  await editors.open({ folder: "/work/Tool.app", editor: "file-manager" });
  assert.deepEqual(calls.map(([, input]) => input), [
    { cwd: "/work/app/run.command", editor: "file-manager", position: {}, projectRoot: "/work/app", reveal: true },
    { cwd: "/work/Tool.app", editor: "file-manager", position: {}, projectRoot: "/work/Tool.app", reveal: true },
  ]);
});

test("the help gives T3 only the app, its version and the system", async () => {
  const { triage, calls } = setup();
  assert.deepEqual(await triage.prepare({ version: "1.2.3", os: "macOS" }), { prompt: "Read the playbook" });
  assert.deepEqual(calls, [[WS_METHODS.serverPrepareTriage, { client: { label: "Skynet", deviceType: "desktop", appVersion: "1.2.3", os: "macOS" } }]]);
  await assert.rejects(triage.prepare({ version: "", os: "macOS" }), { code: "invalid" });
});
