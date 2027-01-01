import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { engineEnv } from "../src/main/engine";
import { buildChildEnv } from "../src/main/shell-env";

let root: string;
beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-engine-"));
});
afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

function put(...files: string[]) {
  for (const file of files) {
    fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
    fs.writeFileSync(path.join(root, file), "");
  }
}

describe("engineEnv", () => {
  it.each([
    ["darwin", "node"],
    ["win32", "node.exe"],
  ] as const)("gives the four paths of the packaged engine on %s", (platform, node) => {
    put(`engine/${node}`, "engine/engine.mjs", "engine/t3/dist/bin.mjs");
    expect(engineEnv({ resourcesDir: root, dataDir: "/data", platform })).toEqual({
      SKYNET_ENGINE_NODE: path.join(root, "engine", node),
      SKYNET_ENGINE_ENTRY: path.join(root, "engine/engine.mjs"),
      SKYNET_ENGINE_T3_ENTRY: path.join(root, "engine/t3/dist/bin.mjs"),
      SKYNET_ENGINE_DATA_DIR: path.join("/data", "engine"),
    });
  });

  it("reads an engine workspace in development", () => {
    put("node/node-v26.15.1-darwin-arm64/bin/node", "node/tools/bin/pnpm", "adapter/src/main.ts", "t3/pin/apps/server/dist/bin.mjs");
    const env = engineEnv({ resourcesDir: "/none", dataDir: "/data", devDir: root, platform: "darwin" });
    expect(env.SKYNET_ENGINE_NODE).toBe(path.join(root, "node/node-v26.15.1-darwin-arm64/bin/node"));
    expect(env.SKYNET_ENGINE_ENTRY).toBe(path.join(root, "adapter/src/main.ts"));
    expect(env.SKYNET_ENGINE_T3_ENTRY).toBe(path.join(root, "t3/pin/apps/server/dist/bin.mjs"));
  });

  it("removes a path from the shell when the build has no engine", () => {
    const engine = engineEnv({ resourcesDir: root, dataDir: "/data" });
    const child = buildChildEnv({ SKYNET_ENGINE_NODE: "/from/the/shell" }, engine);
    expect(child.SKYNET_ENGINE_NODE).toBeUndefined();
    expect(child.SKYNET_ENGINE_ENTRY).toBeUndefined();
  });
});
