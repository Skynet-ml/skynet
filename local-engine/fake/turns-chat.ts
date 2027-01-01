/** Starts T3 with two accounts of the fake CLI in `turns-agent.ts`. */
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { openLocalChat, startSidecar, type PermissionMode, type SidecarOptions } from "../src/index.ts";
import { adapterDir, FAKE_ACCOUNT, makeBaseDir, sidecarOptions, watch } from "../test/harness.ts";

export async function startTurnsChat(changes: Partial<SidecarOptions> = {}) {
  const baseDir = makeBaseDir();
  const folder = join(baseDir, "project");
  mkdirSync(folder);
  const options = sidecarOptions(baseDir);
  const account = (name: string) => ({
    driver: "acpRegistry",
    displayName: name,
    enabled: true,
    config: { source: "local", commandPath: options.nodePath, commandArgs: [join(adapterDir, "fake/turns-agent.ts"), name] },
  });
  const { [FAKE_ACCOUNT]: _unused, ...disabled } = (options.initialSettings as { providerInstances: Record<string, unknown> }).providerInstances;
  const sidecar = await startSidecar({ ...options, ...changes, initialSettings: { providerInstances: { ...disabled, turns_a: account("agent-a"), turns_b: account("agent-b") } } });
  const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  let sent = 0;
  return {
    chat,
    folder,
    sidecar,
    async open(id: string, permissionMode: PermissionMode = "approval-required") {
      await chat.threads.create({ id, folder, title: id, model: { account: "turns_a", model: "default" }, permissionMode });
      const view = watch(chat, id);
      await view.until(() => view.updates.find((update) => update.type === "snapshot"), "snapshot");
      const said = (pattern: RegExp) => view.until(() => pattern.exec(view.reply()) ?? undefined, String(pattern));
      const ends = (count: number) => view.until(() => (view.frames().filter((frame) => frame.event === "turn_end").length >= count ? true : undefined), `${count} turn ends`);
      const send = (text: string, delivery?: "queue" | "steer" | "restart") => chat.turns.send(id, { messageId: `${id}-${++sent}`, text, ...(delivery ? { delivery } : {}) });
      return { ...view, said, ends, send };
    },
    async close() {
      await chat.close();
      await sidecar.stop();
    },
  };
}
