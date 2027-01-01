/** Accounts of the fake CLIs, for the tests of accounts, usage and terminals. */
import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { openLocalChat, startSidecar, type LocalChat, type Sidecar } from "../src/index.ts";
import { adapterDir, makeBaseDir, sidecarOptions } from "../test/harness.ts";

export interface FakeAccounts {
  readonly baseDir: string;
  readonly project: string;
  readonly sidecar: Sidecar;
  readonly chat: LocalChat;
  /** The path of the fake vendor CLI. */
  readonly cli: string;
  /** Gives an account's folder a sign-in and a used percentage, and returns the folder. */
  folder(name: string, state?: { email?: string; used?: number; credits?: number; answers?: boolean }): string;
  stop(): Promise<void>;
}

export async function startFakeAccounts(env: Record<string, string> = {}, prepare: (baseDir: string) => void = () => {}): Promise<FakeAccounts> {
  const baseDir = makeBaseDir();
  const project = join(baseDir, "project");
  mkdirSync(project);
  prepare(baseDir);
  const base = sidecarOptions(baseDir);
  const options = { ...base, env: { ...base.env, ...env } };
  const cli = join(baseDir, "fake cli");
  writeFileSync(cli, `#!/bin/sh\nexec '${options.nodePath}' '${join(adapterDir, "fake/providers-cli.ts")}' "$@"\n`);
  chmodSync(cli, 0o755);
  const sidecar = await startSidecar(options);
  const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  return {
    baseDir, project, sidecar, chat, cli,
    folder(name, state) {
      const path = join(baseDir, "accounts", name);
      mkdirSync(path, { recursive: true });
      if (state) writeFileSync(join(path, "state.json"), JSON.stringify(state));
      return path;
    },
    async stop() {
      await chat.close();
      await sidecar.stop();
    },
  };
}

export async function eventually<T>(read: () => Promise<T | undefined> | T | undefined, what: string, timeoutMs = 30_000): Promise<T> {
  const limit = Date.now() + timeoutMs;
  for (;;) {
    const value = await read();
    if (value !== undefined) return value;
    if (Date.now() > limit) throw new Error(`No ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
}
