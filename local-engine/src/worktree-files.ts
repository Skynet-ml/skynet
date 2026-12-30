/** Reads a worktree with plain Git, for `checkpoints.ts` and `worktrees.ts`. Nothing here changes the folder or the user's index. */
import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { cpSync, existsSync, lstatSync, mkdirSync, mkdtempSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, dirname, join, sep } from "node:path";
import { LocalChatError, type RewindFile, type RefusalReason } from "./types.ts";

export interface Refusal {
  readonly reason: RefusalReason;
  readonly message: string;
}

export function refused({ reason, message }: Refusal, cause?: unknown): LocalChatError {
  const t3Tag = cause instanceof LocalChatError ? cause.t3Tag : undefined;
  return new LocalChatError("refused", message, { cause, reason, ...(t3Tag ? { t3Tag } : {}) });
}

export function realPath(path: string): string {
  return existsSync(path) ? realpathSync.native(path) : path;
}

export function isInside(path: string, folder: string): boolean {
  return (realPath(path) + sep).startsWith(realPath(folder) + sep);
}

/** The parts of the NUL-separated output. `noMatch`: exit code 1 means an empty answer. */
export function git(cwd: string, args: readonly string[], { env = {}, input, noMatch }: { env?: NodeJS.ProcessEnv; input?: readonly string[]; noMatch?: boolean } = {}): Promise<string[]> {
  return new Promise((resolve, reject) => {
    const child = execFile(
      "git",
      ["-c", "core.fsmonitor=false", ...args],
      { cwd, env: { ...process.env, GIT_OPTIONAL_LOCKS: "0", ...env }, maxBuffer: 256 * 1024 * 1024 },
      (error, stdout) => (error && !(noMatch && error.code === 1) ? reject(error) : resolve(stdout.split("\0").filter(Boolean))),
    );
    // Git can end before it reads everything. Its exit code tells what happened.
    child.stdin!.on("error", () => {});
    child.stdin!.end((input ?? []).map((path) => `${path}\0`).join(""));
  });
}

export interface RepositoryBelow {
  /** Relative, with "/". */
  readonly path: string;
  /** The repository around it records which commit of it to use. */
  readonly submodule: boolean;
}

/** The repositories below `cwd`, submodules too. A folder without Git has none. */
export async function repositoriesBelow(cwd: string): Promise<RepositoryBelow[]> {
  const tracked = await git(cwd, ["ls-files", "--stage", "-z"]).catch(() => []);
  const submodules = tracked.filter((entry) => entry.startsWith("160000 ")).map((entry) => entry.slice(entry.indexOf("\t") + 1));
  // Git gives a repository that is no submodule as one name that ends in "/".
  const others = (await git(cwd, ["ls-files", "--others", "--exclude-standard", "-z"]).catch(() => [])).filter((path) => path.endsWith("/")).map((path) => path.slice(0, -1));
  const here = [...submodules.map((path) => ({ path, submodule: true })), ...others.map((path) => ({ path, submodule: false }))].filter(({ path }) => existsSync(join(cwd, path, ".git")));
  const below = await Promise.all(here.map(async (found) => [found, ...(await repositoriesBelow(join(cwd, found.path))).map((inner) => ({ ...inner, path: `${found.path}/${inner.path}` }))]));
  return below.flat().sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
}

const isRules = (path: string) => basename(path).toLowerCase() === ".gitignore";

export interface RestorePlan {
  /** Sorted by path. A renamed file is one `deleted` and one `restored`. */
  readonly files: ReadonlyArray<RewindFile>;
  /** Folders that the plan covers: the worktree and its submodules. */
  readonly folders: ReadonlyArray<string>;
}

/** What T3 would do to the files of `cwd` to go back to the checkpoint `ref`. T3 keeps ignored files and nested repositories. */
export async function restorePlan(cwd: string, ref: string, prefix = ""): Promise<RestorePlan> {
  const scratch = mkdtempSync(join(tmpdir(), "skynet-rewind-"));
  // An index of its own, that holds the checkpoint.
  const env = { GIT_INDEX_FILE: join(scratch, "index") };
  try {
    await git(cwd, ["read-tree", ref], { env });
    const tracked = await git(cwd, ["diff", "--name-status", "--no-renames", "--no-ext-diff", "--ignore-submodules=all", "-z"], { env });
    const files: RewindFile[] = [];
    for (let index = 0; index < tracked.length; index += 2) {
      files.push({ path: tracked[index + 1]!, kind: tracked[index] === "D" ? "restored" : "changed" });
    }
    // A name that ends in "/" is a repository of its own.
    const others = async (...args: string[]) => (await git(cwd, ["ls-files", "--others", ...args, "-z"], { env })).filter((path) => !path.endsWith("/"));
    let extra = await others("--exclude-standard");
    if ([...files.map((file) => file.path), ...extra].some(isRules)) {
      // T3 brings the old ignore rules back and applies those, so a file that is ignored now can go too.
      const rules = join(scratch, "rules");
      mkdirSync(rules);
      const old = await git(cwd, ["ls-files", "-z", "--", ":(glob,icase)**/.gitignore"], { env });
      await git(cwd, ["checkout-index", "-z", "--stdin", `--prefix=${rules}/`], { env, input: old });
      const all = await others();
      const visible = new Set(extra);
      for (const path of all.filter((entry) => isRules(entry) && !visible.has(entry))) {
        mkdirSync(dirname(join(rules, path)), { recursive: true });
        cpSync(join(cwd, path), join(rules, path));
      }
      const [gitDir] = await git(cwd, ["rev-parse", "--absolute-git-dir"]);
      const ignored = new Set(
        await git(rules, ["check-ignore", "--no-index", "-z", "--stdin"], {
          env: { ...env, GIT_DIR: gitDir!.replace(/\n$/, ""), GIT_WORK_TREE: rules },
          input: all,
          noMatch: true,
        }),
      );
      extra = all.filter((path) => !ignored.has(path));
    }
    files.push(...extra.map((path) => ({ path, kind: "deleted" as const })));

    const folders = [cwd];
    for (const entry of await git(cwd, ["ls-files", "--stage", "-z"], { env })) {
      if (!entry.startsWith("160000 ")) continue;
      const path = entry.slice(entry.indexOf("\t") + 1);
      const submodule = join(cwd, path);
      folders.push(submodule);
      if (!existsSync(join(submodule, ".git"))) continue;
      // T3 leaves a submodule without this checkpoint as it is.
      if ((await git(submodule, ["rev-parse", "--verify", "--quiet", `${ref}^{commit}`], { noMatch: true })).length === 0) continue;
      const inner = await restorePlan(submodule, ref, `${path}/`);
      files.push(...inner.files);
      folders.push(...inner.folders);
    }
    return {
      files: files.map((file) => ({ ...file, path: prefix + file.path })).sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0)),
      folders,
    };
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

/** Changes when the list changes, or when somebody writes one of the listed files again. */
export function fingerprint(cwd: string, files: ReadonlyArray<RewindFile>, point: readonly string[]): string {
  const hash = createHash("sha256").update(JSON.stringify(point));
  for (const { path, kind } of files) {
    const stat = lstatSync(join(cwd, path), { bigint: true, throwIfNoEntry: false });
    hash.update(JSON.stringify([path, kind, stat ? [stat.ino, stat.mode, stat.size, stat.mtimeNs, stat.ctimeNs].map(String) : null]));
  }
  return hash.digest("hex");
}
