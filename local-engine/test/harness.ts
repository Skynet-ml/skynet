/** Starts an isolated T3 server for a test: no vendor CLI, no user files, no network, own folder. */
import { constants, cpSync, existsSync, globSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, symlinkSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { userInfo } from "node:os";
import { dirname, join, resolve } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
// @ts-expect-error A build script without types.
import { buildGuestPages } from "../guest/build.mjs";
import type { ChatStreamEvents, ChatStreamFrame, ChatUpdate, LocalChat } from "../src/index.ts";
import { startSidecar, type Sidecar, type SidecarOptions } from "../src/sidecar.ts";

export const adapterDir = realpathSync(resolve(dirname(fileURLToPath(import.meta.url)), ".."));
/** Where `scripts/link-t3.sh` points. */
export const t3Dir = readFileSync(join(adapterDir, "node_modules/.t3-checkout"), "utf8").trim();
/** Holds `t3/<checkout>`, `node/` and `home/`. T3 writes only there. */
export const workspaceDir = realpathSync(join(t3Dir, "../.."));
export const FAKE_ACCOUNT = "skynet_fake";

/** Skynet's own contract, checked with the `ajv` that T3 already has. */
const checkFrame = (() => {
  const [ajv] = globSync(join(t3Dir, "node_modules/.pnpm/ajv@8.*/node_modules/ajv/dist/2020.js"));
  if (!ajv) throw new Error("T3's packages have no ajv 8.");
  const { default: Ajv } = createRequire(import.meta.url)(ajv);
  const schema = JSON.parse(readFileSync(join(adapterDir, "../contracts/chat-stream/schema.json"), "utf8"));
  const validate = new Ajv({ strict: false, validateFormats: false }).compile(schema);
  return (frame: ChatStreamFrame) => {
    if (!validate(frame)) throw new Error(`Not in the chat-stream schema: ${JSON.stringify(frame)} ${JSON.stringify(validate.errors).slice(0, 1500)}`);
  };
})();

export function makeBaseDir(): string {
  const parent = join(workspaceDir, "home", "runs");
  mkdirSync(parent, { recursive: true });
  return mkdtempSync(join(parent, "t3-"));
}

/**
 * The home folder that the sandbox closes. It comes from the system, because `HOME` is a test folder here.
 * With a folder outside it, the sandbox would close the wrong home, so that is refused.
 */
export function protectedHome(folders: ReadonlyArray<string>): string {
  const home = realpathSync(userInfo().homedir);
  for (const folder of folders) {
    if (!folder.startsWith(`${home}/`)) throw new Error(`${folder} is not in the home folder ${home}, so the sandbox cannot protect the user's files.`);
  }
  return home;
}

/** Fails closed: a test never starts T3 without the sandbox. */
export function sidecarOptions(baseDir: string): SidecarOptions {
  const home = join(baseDir, "home");
  const temporary = join(baseDir, "tmp");
  mkdirSync(home, { recursive: true });
  mkdirSync(temporary, { recursive: true });
  const userHome = protectedHome([adapterDir, workspaceDir]);
  const profile = join(baseDir, "test.sb");
  const template = readFileSync(join(adapterDir, "scripts/test-sandbox.sb.in"), "utf8");
  writeFileSync(profile, template.replaceAll("@ROOT@", workspaceDir).replaceAll("@ADAPTER@", adapterDir).replaceAll("@HOME@", userHome));
  const entry = join(t3Dir, "apps/server/dist/bin.mjs");
  if (!existsSync(entry)) throw new Error(`Build T3 first: ${entry}`);
  const nodeDir = dirname(realpathSync(process.execPath));
  if (!nodeDir.startsWith(`${workspaceDir}/`)) throw new Error(`Run the tests with the Node in ${workspaceDir}/node, not ${process.execPath}.`);
  return {
    entry,
    baseDir,
    nodePath: join(nodeDir, "node"),
    env: {
      HOME: home,
      TMPDIR: temporary,
      PATH: `${nodeDir}:/usr/bin:/bin:/usr/sbin:/sbin`,
      SHELL: join(adapterDir, "scripts/stub-shell.sh"),
      LANG: "en_US.UTF-8",
      GIT_CONFIG_NOSYSTEM: "1",
      // Without it, `/usr/bin/git` asks xcode-select, which the sandbox stops.
      DEVELOPER_DIR: "/Library/Developer/CommandLineTools",
      GIT_AUTHOR_NAME: "t", GIT_AUTHOR_EMAIL: "t@example.invalid", GIT_COMMITTER_NAME: "t", GIT_COMMITTER_EMAIL: "t@example.invalid",
    },
    wrapper: ["/usr/bin/sandbox-exec", "-f", profile],
    initialSettings: {
      providerInstances: {
        codex: { driver: "codex", enabled: false },
        claudeAgent: { driver: "claudeAgent", enabled: false },
        [FAKE_ACCOUNT]: {
          driver: "acpRegistry",
          displayName: "Skynet fake agent",
          enabled: true,
          config: { source: "local", commandPath: join(nodeDir, "node"), commandArgs: [join(adapterDir, "fake/acp-agent.ts")] },
        },
      },
    },
  };
}

export async function startTestSidecar(baseDir = makeBaseDir()): Promise<{ sidecar: Sidecar; baseDir: string }> {
  return { sidecar: await startSidecar(sidecarOptions(baseDir)), baseDir };
}

/** Lets the moves of a chat begin, as the backend does while it holds no change of the chat's mode. */
export async function letMove(chat: LocalChat, chatId: string): Promise<void> {
  for (let step: "start" | "go" = "start"; (await chat.handoff.proceed(chatId, step)) !== "over"; step = "go") await sleep(100);
}

/** Collects updates and waits for one that matches. */
export function watch(chat: LocalChat, chatId: string) {
  const updates: ChatUpdate[] = [];
  const checks = new Set<() => void>();
  const stop = chat.stream.open(chatId, (update) => {
    updates.push(update);
    for (const check of [...checks]) check();
  });
  /** What the UI holds now: the frames of the last snapshot, then the live ones after it. */
  const frames = () => {
    let held: ChatStreamFrame[] = [];
    for (const update of updates) {
      if (update.type === "snapshot") held = update.snapshot.messages.flatMap((message) => [...message.frames]);
      if (update.type === "frame") held.push(update.frame);
    }
    held.forEach(checkFrame);
    return held;
  };
  const until = <T>(find: () => T | undefined, what: string) =>
    new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`No ${what}. Got ${JSON.stringify(updates).slice(-3000)}`)), 30_000);
      const check = () => {
        const value = find();
        if (value === undefined) return;
        clearTimeout(timer);
        checks.delete(check);
        resolve(value);
      };
      checks.add(check);
      check();
    });
  /** Waits for the n-th frame of one kind (from 0). */
  const frame = <E extends keyof ChatStreamEvents>(event: E, index = 0): Promise<ChatStreamEvents[E]> =>
    until(() => frames().filter((entry): entry is Extract<ChatStreamFrame, { event: E }> => entry.event === event)[index]?.data as ChatStreamEvents[E] | undefined, `${event} ${index}`);
  /** The reply as Skynet's UI joins it. */
  const reply = () =>
    frames().reduce(
      (text, entry) => (entry.event === "message_patch" && !entry.data.parent_id ? text.slice(0, text.length - (entry.data.replace ?? 0)) + entry.data.chunk : text),
      "",
    );
  return { updates, frames, until, frame, reply, stop };
}

/** T3 with the companies for speech played by the server at `url`. */
export function startSpeechSidecar(url: string): Promise<Sidecar> {
  const options = sidecarOptions(makeBaseDir());
  return startSidecar({ ...options, env: { ...options.env, FAKE_VOICES: url, NODE_OPTIONS: `--import=${join(adapterDir, "fake/voice-fetch.ts")}` } });
}

/** A package that T3 has for its own build and tests. */
export function fromT3(name: string, file: string) {
  const [found] = globSync(join(t3Dir, `node_modules/.pnpm/${name}@*/node_modules/${name}/${file}`));
  if (!found) throw new Error(`T3's packages have no ${name}.`);
  return createRequire(import.meta.url)(found);
}

/** The pinned server as the app ships it: the same files, with Skynet's pages beside them. Gives its entry. */
export async function serverWithPages(): Promise<string> {
  const server = join(makeBaseDir(), "server");
  mkdirSync(server);
  cpSync(join(t3Dir, "apps/server/dist"), join(server, "dist"), { recursive: true, mode: constants.COPYFILE_FICLONE });
  symlinkSync(join(t3Dir, "apps/server/node_modules"), join(server, "node_modules"));
  await buildGuestPages(fromT3("esbuild", "lib/main.js"), join(server, "dist/client"));
  return join(server, "dist/bin.mjs");
}
