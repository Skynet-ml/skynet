/**
 * Starts a workflow by hand. T3's socket has no request for it, so this runs T3's own `workflow start` command, which
 * finds the running server in the base folder and ends after one call.
 */
import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { QUIET_ENV, type SidecarOptions } from "./sidecar.ts";
import { LocalChatError } from "./types.ts";

export type WorkflowServer = Pick<SidecarOptions, "entry" | "baseDir" | "nodePath" | "env" | "wrapper">;

const LIMIT_MS = 60_000;

export function createWorkflowStart({ entry, baseDir, nodePath, env, wrapper = [] }: WorkflowServer) {
  return (name: string, input: string): Promise<string> => {
    // The command would read it as a flag.
    if (name.startsWith("-")) throw new LocalChatError("invalid", "This is not the name of a workflow.");
    const [command, ...args] = [...wrapper, nodePath, entry, "workflow", "start", name, `--base-dir=${baseDir}`, `--input=${input}`, `--key=${randomUUID()}`, "--json"];
    return new Promise((resolve, reject) => {
      execFile(command!, args, { env: { ...env, ...QUIET_ENV }, timeout: LIMIT_MS, maxBuffer: 16 * 1024 * 1024 }, (error, stdout, stderr) => {
        try {
          if (!error) return resolve((JSON.parse(stdout) as { run: { runId: string } }).run.runId);
        } catch (cause) {
          return reject(new LocalChatError("refused", "T3 gave no run.", { cause }));
        }
        reject(new LocalChatError("refused", stderr.trim().slice(-2000) || "T3 did not start the workflow.", /payload|input/i.test(stderr) ? { reason: "input" } : {}));
      });
    });
  };
}
