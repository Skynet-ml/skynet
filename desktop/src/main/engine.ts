import fs from "node:fs";
import path from "node:path";
import { executableName, isWindows, type Platform } from "./platform";

/** Development only: a folder with an engine bundle, or an engine workspace (node/, adapter/ and t3/pin/). */
export const ENGINE_DIR_ENV = "SKYNET_DESKTOP_ENGINE_DIR";

/**
 * The paths that the backend needs to start the chat engine. The backend starts
 * and stops it, because the backend is its only client. A path stays undefined
 * when the file is missing: the backend then keeps the engine off and says why.
 */
export type EngineEnv = Record<
  "SKYNET_ENGINE_NODE" | "SKYNET_ENGINE_ENTRY" | "SKYNET_ENGINE_T3_ENTRY" | "SKYNET_ENGINE_DATA_DIR",
  string | undefined
>;

export interface EngineOptions {
  resourcesDir: string;
  dataDir: string;
  /** The value of ENGINE_DIR_ENV. The packaged app passes undefined. */
  devDir?: string;
  platform?: Platform;
}

export function engineEnv({ resourcesDir, dataDir, devDir, platform }: EngineOptions): EngineEnv {
  const nodeName = executableName("node", platform);
  const dir = devDir ? path.resolve(devDir) : path.join(resourcesDir, "engine");
  // An unpacked official Node release keeps its folder name, such as node-v26.15.1-darwin-arm64. A workspace holds one.
  const nodeRoot = path.join(dir, "node");
  const release = fs.statSync(nodeRoot, { throwIfNoEntry: false })?.isDirectory() ? fs.readdirSync(nodeRoot).find((name) => name.startsWith("node-v")) : undefined;
  const find = (...files: string[]) => files.map((file) => path.join(dir, file)).find((file) => fs.statSync(file, { throwIfNoEntry: false })?.isFile());
  return {
    SKYNET_ENGINE_NODE: find(nodeName, path.join("node", release ?? "", isWindows(platform) ? "" : "bin", nodeName)),
    SKYNET_ENGINE_ENTRY: find("engine.mjs", path.join("adapter", "src", "main.ts")),
    SKYNET_ENGINE_T3_ENTRY: find(path.join("t3", "dist", "bin.mjs"), path.join("t3", "pin", "apps", "server", "dist", "bin.mjs")),
    SKYNET_ENGINE_DATA_DIR: path.join(dataDir, "engine"),
  };
}
