/**
 * The copy of a project to a linked computer: Git clones it there, and the files that Git ignores go over the link.
 * Their contents stay in the memory of this process. They are never returned or logged.
 */
import { isAbsolute, posix, win32 } from "node:path";
import { readClones, text, toClone } from "./clones.ts";
import type { T3Connection } from "./connection.ts";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { linkedEngines, linkedProblem } from "./linked-engine.ts";
import { projectFor } from "./project.ts";
import { ORCHESTRATION, WS_METHODS, cloneUrlForProtocol, cloneUrlProtocol, getAddProjectInitialQuery, getCloneDestinationPath, getCloneDirectoryPath, id, projectSubdirectory, withoutRemoteUrlCredentials } from "./t3.ts";
import { LocalChatError, type ProjectCopiesApi, type ProjectCopy, type ProjectCopyAddress, type ProjectCopyFailure, type RepositoryClone } from "./types.ts";

/** T3's `COPIED_FILES_MAX_COUNT`. */
const MOST_FILES = 200;
/** T3 reads at most this much of a file. */
const LARGEST_FILE = 1024 * 1024;
const TRY_AGAIN_MS = 3_000;
const IDENTITY_MS = 5_000;
/** A session that broke without a sign gives no answer, and Cancel and Remove must not wait for it. */
const ANSWER_MS = 10_000;
/** T3 copies these unless the user says no. */
const USUAL_FILE = /^(?:\.env(?:\..+)?|\.envrc|\.dev\.vars)$/;

type Read = { readonly path: string } & ({ readonly contents: string } | { readonly reason: ProjectCopyFailure["reason"] });

interface Run {
  copy: ProjectCopy;
  /** The chosen files that did not go yet. */
  paths: readonly string[];
  /** Their contents. They leave memory as soon as the copy fails, stops or ends. A new try reads the files again. */
  reads: Map<string, Read> | undefined;
  /** False after Cancel. No file goes then, also when the clone goes on there. */
  send: boolean;
  readonly read: (path: string) => Promise<Read>;
  readonly base64: boolean;
  readonly subdirectory: string;
  /** When an earlier clone of the same project started there. */
  readonly earlierStart: string | undefined;
  /** Nothing follows the clone now. */
  over: boolean;
  stop: () => void;
}

const invalid = (message: string) => new LocalChatError("invalid", message);
const keyOf = (environmentId: string, clone: string) => JSON.stringify([environmentId, clone]);

function toFiles(files: unknown): string[] {
  if (!Array.isArray(files) || files.length > MOST_FILES) throw invalid("The list of files is not valid.");
  for (const path of files) {
    // T3 also reads a file outside the project by its full path.
    if (typeof path !== "string" || !path || path.includes("\0") || isAbsolute(path) || path.split(/[\\/]/).includes("..")) throw invalid("A file is not inside the project.");
  }
  return [...new Set(files as string[])];
}

/** The answer, or `undefined` when the other computer does not give it in time. */
async function inTime<T>(answer: Promise<T>): Promise<T | undefined> {
  let timer: NodeJS.Timeout | undefined;
  try {
    return await Promise.race([answer, new Promise<undefined>((resolve) => (timer = setTimeout(resolve, ANSWER_MS, undefined)))]);
  } finally {
    clearTimeout(timer);
  }
}

/** The state of a copy whose files stay here. */
const notSent = ({ paths }: Run): Pick<ProjectCopy, "files" | "failures"> => ({ files: paths.length ? "failed" : "none", failures: paths.map((path) => ({ path, reason: "not_sent" })) });

const pause = (run: Run) =>
  new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, TRY_AGAIN_MS);
    run.stop = () => (clearTimeout(timer), resolve());
  });

/** T3 drops the mark at the start of a UTF-8 file. Only then the text is exactly 3 bytes shorter than the file. */
const withMark = ({ contents, byteLength }: { readonly contents: string; readonly byteLength: number }) => (byteLength - Buffer.byteLength(contents) === 3 ? `\uFEFF${contents}` : contents);

export function createProjectCopies(context: Context): ProjectCopiesApi {
  const { connection, shell } = context;
  const engines = linkedEngines(connection);
  const runs = new Map<string, Run>();
  const watchers = new Set<(copies: readonly ProjectCopy[]) => void>();
  const list = () => [...runs.values()].map(({ copy }) => copy);
  const tell = () => watchers.forEach((watcher) => watcher(list()));
  const end = (run: Run) => {
    run.over = true;
    run.reads = undefined;
    run.stop();
  };
  connection.onState((state) => {
    if (state === "closed") runs.forEach(end);
  });

  const identityOf = async (folder: string) => {
    const project = await projectFor(context, text(folder, "folder"));
    // T3 asks Git for the repository a moment after the project exists. Until then it says the same as for a project without one.
    const identity = await shell.until(() => shell.repositoryIdentity(project) ?? undefined, IDENTITY_MS).catch((error: unknown) => {
      if (connection.state === "connected") return null;
      throw error;
    });
    return { root: shell.folderPath(project), identity };
  };

  const addressesOf = (identity: Awaited<ReturnType<typeof identityOf>>["identity"]): ProjectCopyAddress[] => {
    const url = withoutRemoteUrlCredentials(identity?.origin?.remoteUrl ?? identity?.locator.remoteUrl ?? "");
    if (!url) return [];
    const own = cloneUrlProtocol(url);
    if (!own) return [{ protocol: "other", url }];
    const other = own === "ssh" ? "https" : "ssh";
    const changed = cloneUrlForProtocol(url, other);
    return [{ protocol: own, url }, ...(changed ? [{ protocol: other, url: changed } as const] : [])];
  };

  /**
   * A clone that failed leaves its project there with an empty folder, and one that broke off has no branch yet.
   * Git writes the index after the last file, so one that broke off between its files has branches and no index.
   * Files that are changed or deleted there are no sign: the user can do that after a complete clone.
   * No index is no sign either when Git had no files to write: the remote's HEAD names no branch, so there is no local one.
   */
  const landed = async (there: T3Connection, { id: clone, folder }: RepositoryClone): Promise<boolean> => {
    const { projects } = await there.call(ORCHESTRATION.getArchivedShellSnapshot, {});
    if (!projects.some((project) => project.id === clone)) return false;
    const { isRepo, isAtRepositoryRoot, totalCount } = await there.call(WS_METHODS.vcsListRefs, { cwd: id(folder), limit: 1 });
    if (!isRepo || isAtRepositoryRoot === false || totalCount === 0) return false;
    const local = await there.call(WS_METHODS.vcsListRefs, { cwd: id(folder), limit: 1, refKind: "local" });
    if (local.totalCount === 0) return true;
    // An older T3 reads text only, and the index is not text.
    const config = await there.call(WS_METHODS.serverGetConfig, {});
    if (config.environment.capabilities.base64FileTransfer !== true) return true;
    const index = await there.call(WS_METHODS.projectsReadFile, { cwd: id(folder), relativePath: ".git/index", allowMissing: true, encoding: "base64" });
    return index.byteLength > 0;
  };

  /** Follows the clone until it ends. The session with the computer can go and come back in between. */
  async function follow(run: Run): Promise<"done" | "gone" | "not_linked"> {
    while (!run.over) {
      let there: T3Connection;
      try {
        there = (await engines.open(run.copy.environmentId)).connection;
      } catch (error) {
        if (error instanceof LocalChatError && error.reason === "not_linked") return "not_linked";
        if (!run.over) await pause(run);
        continue;
      }
      if (run.over) break;
      let asks = false;
      const result = await new Promise<"done" | "absent" | undefined>((resolve) => {
        const finish = (value?: "done" | "absent") => {
          queueMicrotask(() => (stopClones(), stopState()));
          resolve(value);
        };
        const stopState = there.onState((state) => state === "closed" && finish());
        const stopClones = there.subscribe(
          WS_METHODS.subscribeProjectClones,
          () => ({}),
          (clones) => {
            if (run.over) return;
            const clone = clones.find(({ projectId }) => projectId === run.copy.clone.id);
            // T3 lists a clone before it answers the start, and forgets one that is done after a moment or when it starts again.
            if (!clone) return finish("absent");
            // A project that was there before can still show its earlier clone.
            if (clone.startedAt === run.earlierStart) return;
            const stopping = run.copy.stopping && clone.phase === "running";
            run.copy = { ...run.copy, clone: toClone(clone), stopping };
            if (clone.phase === "failed" || clone.phase === "cancelled") run.reads = undefined;
            tell();
            if (clone.phase === "done") return finish("done");
            // The user cancelled while this computer was away.
            if (!stopping || asks) return;
            asks = true;
            void there.call(WS_METHODS.projectCloneCancel, { projectId: clone.projectId }).catch(() => (asks = false));
          },
          () => finish(),
        );
        run.stop = () => finish();
        if (there.state === "closed") finish();
      });
      if (result === "done") return "done";
      if (result === "absent" && !run.over) {
        const is = await inTime(landed(there, run.copy.clone).catch(() => undefined));
        if (is !== undefined) return is ? "done" : "gone";
      }
      // A computer that ends each session at once must not get a new one without a pause.
      if (!run.over) await pause(run);
    }
    return "gone";
  }

  const readAll = async (run: Pick<Run, "read" | "paths">) => new Map(await Promise.all(run.paths.map(async (path) => [path, await run.read(path)] as const)));

  async function write(run: Run): Promise<ProjectCopyFailure[]> {
    const failures: ProjectCopyFailure[] = [];
    const { folder: cwd } = run.copy.clone;
    const { subdirectory, base64 } = run;
    for (const path of run.paths) {
      const read = run.reads?.get(path);
      if (!run.send || !read) {
        failures.push({ path, reason: "not_sent" });
        continue;
      }
      if ("reason" in read) {
        failures.push(read);
        continue;
      }
      let sent = false;
      const save = async (folder: string, relativePath: string) => {
        // The link can end between two files, and then no more of them may go.
        const { connection: there } = await engines.open(run.copy.environmentId);
        if (run.over || !run.send) return;
        await there.call(WS_METHODS.projectsWriteFile, { cwd: id(folder), relativePath, contents: read.contents, ...(base64 ? { encoding: "base64" } : {}) });
        sent = true;
      };
      try {
        // The project stays at the top of the repository when the clone does not have the folder.
        if (subdirectory) await save(`${cwd}/${subdirectory}`, path).catch(() => save(cwd, `${subdirectory}/${path}`));
        else await save(cwd, path);
        if (!sent) failures.push({ path, reason: "not_sent" });
      } catch {
        failures.push({ path, reason: "not_written" });
      }
      run.reads?.delete(path);
    }
    return failures;
  }

  /** Brings the copy to its end: the clone, and then the files. */
  async function finish(run: Run): Promise<void> {
    const result = await follow(run);
    if (run.over) return;
    if (result === "gone") run.copy = { ...run.copy, ...notSent(run), clone: { ...run.copy.clone, phase: "failed" }, stopping: false, gone: true };
    else if (result === "not_linked") run.copy = { ...run.copy, ...notSent(run), stopping: false, linked: false };
    else {
      run.copy = { ...run.copy, clone: { ...run.copy.clone, phase: "done" }, stopping: false };
      if (!run.send) run.copy = { ...run.copy, ...notSent(run) };
      else if (run.paths.length) {
        run.copy = { ...run.copy, files: "copying" };
        tell();
        if (!run.reads) {
          const reads = await readAll(run);
          if (run.over) return;
          if (run.send) run.reads = reads;
        }
        const failures = await write(run);
        if (run.over) return;
        run.copy = { ...run.copy, files: failures.length ? "failed" : "done", failures, stopping: false };
      }
    }
    end(run);
    tell();
  }

  const runOf = (environmentId: string, clone: string) => {
    const run = runs.get(keyOf(environmentId, clone));
    if (!run) throw new LocalChatError("not_found", "There is no such copy.");
    return run;
  };

  return {
    async browse({ environmentId, path }) {
      if (typeof path !== "string" || path.length > 4_000 || path.includes("\0")) throw invalid("The folder is not valid.");
      const { connection: there } = await engines.open(environmentId);
      const from = path.trim() || "~";
      // T3 lists a folder only with a slash at the end. Without one it completes the last name.
      const { parentPath, entries } = await there.call(WS_METHODS.filesystemBrowse, { partialPath: id(from === "~" || /[\\/]$/.test(from) ? from : `${from}/`) });
      const above = (/^[A-Za-z]:|^\\\\/.test(parentPath) ? win32 : posix).dirname(parentPath);
      return { path: parentPath, parent: above === parentPath ? null : above, folders: entries.map(({ name, fullPath }) => ({ name, path: fullPath })) };
    },

    async prepare({ folder }) {
      const { identity } = await identityOf(folder);
      const addresses = addressesOf(identity);
      if (!identity || !addresses[0]) return { addresses: [], targets: [] };
      const { url } = addresses[0];
      const { links } = await connection.call(WS_METHODS.peerLinksList, {});
      const targets = await Promise.all(
        links
          .filter(({ access, status }) => access === "full-access" && status === "reachable")
          .map(async ({ environmentId }) => {
            try {
              const engine = await engines.open(environmentId);
              const [{ projects }, { settings, environment }] = await Promise.all([
                engine.connection.call(ORCHESTRATION.getArchivedShellSnapshot, {}),
                engine.connection.call(WS_METHODS.serverGetConfig, {}),
              ]);
              if (projects.some(({ repositoryIdentity }) => repositoryIdentity?.canonicalKey === identity.canonicalKey)) return [];
              const destination = getCloneDestinationPath(getAddProjectInitialQuery(settings.addProjectBaseDirectory), getCloneDirectoryPath(url, settings.ghqCloneLayout === true));
              return [{ environmentId, name: engine.name || environment.label, destination }];
            } catch (error) {
              if (!(error instanceof LocalChatError)) throw error;
              return [];
            }
          }),
      );
      return { addresses, targets: targets.flat().sort((a, b) => a.name.localeCompare(b.name) || a.environmentId.localeCompare(b.environmentId)) };
    },

    async files({ folder, query }) {
      const { files, truncated } = await connection.call(WS_METHODS.projectsListIgnoredFiles, { cwd: id(text(folder, "folder")), ...(query ? { query: query.slice(0, 256) } : {}) });
      return {
        files: files.map(({ path, byteLength }) => ({ path, bytes: byteLength, tooLarge: byteLength > LARGEST_FILE, usual: byteLength <= LARGEST_FILE && USUAL_FILE.test(path.split("/").at(-1)!) })),
        truncated,
      };
    },

    async start({ folder, environmentId, protocol, destination, files }) {
      const paths = toFiles(files);
      const path = text(destination, "folder");
      const { root, identity } = await identityOf(folder);
      const address = addressesOf(identity).find((one) => one.protocol === protocol);
      if (!identity || !address) throw invalid("The project has no such address.");
      const engine = await engines.open(environmentId);
      const [here, config] = await Promise.all([connection.call(WS_METHODS.serverGetConfig, {}), engine.connection.call(WS_METHODS.serverGetConfig, {})]);
      const base64 = here.environment.capabilities.base64FileTransfer === true && config.environment.capabilities.base64FileTransfer === true;
      const read = async (relativePath: string): Promise<Read> => {
        try {
          const file = await connection.call(WS_METHODS.projectsReadFile, { cwd: id(root), relativePath, ...(base64 ? { encoding: "base64" } : {}) });
          // A link that leads out of the project would take a file that the list does not show.
          if (file.readOnly) return { path: relativePath, reason: "not_read" };
          return file.truncated ? { path: relativePath, reason: "too_large" } : { path: relativePath, contents: base64 ? file.contents : withMark(file) };
        } catch {
          return { path: relativePath, reason: "not_read" };
        }
      };
      // The files go as they are now, and not as they are when the clone ends.
      const reads = await readAll({ read, paths });
      const { connection: there } = await engines.open(environmentId);
      const earlier = await inTime(readClones(there));
      if (!earlier) throw linkedProblem("offline");
      const subdirectory = projectSubdirectory(identity.rootPath, root);
      const title = root.split(/[\\/]/).findLast(Boolean) ?? root;
      const started = await there.call(WS_METHODS.projectCloneStart, {
        projectId: id(crypto.randomUUID()),
        title: id(title),
        createdAt: id(new Date().toISOString()),
        remoteUrl: id(address.url),
        destinationPath: id(path),
        ...(subdirectory ? { subdirectory: id(subdirectory) } : {}),
      });
      const clone: RepositoryClone = { id: started.projectId, folder: started.cwd, name: identity.displayName ?? title, phase: "running", stage: "connecting", percent: null, stalled: false, error: null };
      const run: Run = {
        copy: { environmentId, computer: engine.name || config.environment.label, clone, files: paths.length ? "waiting" : "none", failures: [], linked: true, stopping: false, gone: false },
        paths,
        reads,
        send: true,
        read,
        base64,
        subdirectory,
        earlierStart: earlier.find(({ projectId }) => projectId === started.projectId)?.startedAt,
        over: false,
        stop: () => {},
      };
      const key = keyOf(environmentId, started.projectId);
      const old = runs.get(key);
      if (old) end(old);
      runs.set(key, run);
      tell();
      void finish(run);
      return { environmentId, id: started.projectId };
    },

    async cancel(environmentId, clone) {
      const run = runOf(environmentId, clone);
      if (run.over) return false;
      // The files stay here from now on, whatever the other computer answers.
      run.send = false;
      run.reads = undefined;
      const { phase } = run.copy.clone;
      if (phase === "done") {
        // The files of a new try can wait for a computer that is away.
        if (run.copy.files === "waiting") {
          run.copy = { ...run.copy, ...notSent(run) };
          end(run);
        } else run.copy = { ...run.copy, stopping: true };
        tell();
        return true;
      }
      if (phase !== "running") return false;
      run.copy = { ...run.copy, stopping: true };
      tell();
      const ask = async () => (await (await engines.open(environmentId)).connection.call(WS_METHODS.projectCloneCancel, { projectId: id(clone) })).applied;
      // Without an answer, `follow` asks again when the computer is back.
      return (await inTime(ask().catch(() => undefined))) ?? true;
    },

    async retry(environmentId, clone) {
      const run = runOf(environmentId, clone);
      const { copy, send } = run;
      if (run.over) {
        if (!copy.linked || copy.gone || copy.files !== "failed") return false;
        // The loop of the try before can still wait for the other computer. It keeps its own run, which stays over.
        const next: Run = { ...run, copy: { ...copy, files: "waiting", failures: [] }, paths: copy.failures.map(({ path }) => path), send: true, over: false, stop: () => {} };
        runs.set(keyOf(environmentId, clone), next);
        tell();
        void finish(next);
        return true;
      }
      const { connection: there } = await engines.open(environmentId);
      // The clone can end before the answer is here.
      run.send = true;
      const applied = await there.call(WS_METHODS.projectCloneRetry, { projectId: id(clone) }).then((answer) => answer.applied, (error: unknown) => {
        run.send = send;
        throw error;
      });
      if (!applied) run.send = send;
      return applied;
    },

    async dismiss(environmentId, clone) {
      const run = runOf(environmentId, clone);
      if (!run.over) {
        const clear = async () => {
          const { connection: there } = await engines.open(environmentId);
          // The list there is the truth: another window can start the clone again, or remove it. Without `force`, T3 refuses a project that has chats.
          const now = (await readClones(there)).find(({ projectId }) => projectId === clone);
          if (now && now.phase !== "failed" && now.phase !== "cancelled") return "runs";
          if (now) await there.call(WS_METHODS.projectsMutate, { type: "project.delete", commandId: newCommandId(), projectId: id(clone) });
          return "clear";
        };
        // A computer that is away, or that keeps the project, does not keep the copy in this list.
        if ((await inTime(clear().catch(() => undefined))) === "runs" && !run.copy.stopping && !run.over) throw invalid("The copy still runs.");
      }
      const key = keyOf(environmentId, clone);
      if (runs.get(key) !== run) return;
      end(run);
      runs.delete(key);
      tell();
    },

    watch(onChange) {
      watchers.add(onChange);
      onChange(list());
      return () => void watchers.delete(onChange);
    },
  };
}
