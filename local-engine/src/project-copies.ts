/**
 * The copy of a project to a linked computer: Git clones it there, and the files that Git ignores go over the link.
 * Their contents stay in the memory of this process. They are never returned or logged.
 */
import { isAbsolute } from "node:path";
import { readClones, text, toClone } from "./clones.ts";
import type { T3Connection } from "./connection.ts";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { linkedEngines } from "./linked-engine.ts";
import { projectFor } from "./project.ts";
import { ORCHESTRATION, WS_METHODS, cloneUrlForProtocol, cloneUrlProtocol, getAddProjectInitialQuery, getCloneDestinationPath, getCloneDirectoryPath, id, projectSubdirectory, withoutRemoteUrlCredentials } from "./t3.ts";
import { LocalChatError, type ProjectCopiesApi, type ProjectCopy, type ProjectCopyAddress, type ProjectCopyFailure, type RepositoryClone } from "./types.ts";

/** T3's `COPIED_FILES_MAX_COUNT`. */
const MOST_FILES = 200;
/** T3 reads at most this much of a file. */
const LARGEST_FILE = 1024 * 1024;
const TRY_AGAIN_MS = 3_000;
const IDENTITY_MS = 5_000;
/** T3 copies these unless the user says no. */
const USUAL_FILE = /^(?:\.env(?:\..+)?|\.envrc|\.dev\.vars)$/;

type Read = { readonly path: string } & ({ readonly contents: string } | { readonly reason: ProjectCopyFailure["reason"] });

interface Run {
  copy: ProjectCopy;
  /** The clone ended well or is gone, so nothing follows it. */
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

  /** Follows the clone until it ends. The session with the computer can go and come back in between. */
  async function follow(run: Run, earlierStart: string | undefined): Promise<"done" | "gone" | "not_linked"> {
    let seen = false;
    while (!run.over) {
      let there: T3Connection;
      try {
        there = (await engines.open(run.copy.environmentId)).connection;
      } catch (error) {
        if (error instanceof LocalChatError && error.reason === "not_linked") return "not_linked";
        await pause(run);
        continue;
      }
      if (run.over) break;
      const result = await new Promise<"done" | "gone" | undefined>((resolve) => {
        const finish = (value?: "done" | "gone") => {
          queueMicrotask(() => (stopClones(), stopState()));
          resolve(value);
        };
        const stopState = there.onState((state) => state === "closed" && finish());
        const stopClones = there.subscribe(
          WS_METHODS.subscribeProjectClones,
          () => ({}),
          (clones) => {
            if (run.over) return;
            // A project that was there before can still show its earlier clone.
            const clone = clones.find(({ projectId, startedAt }) => projectId === run.copy.clone.id && startedAt !== earlierStart);
            if (!clone) return seen ? finish("gone") : undefined;
            seen = true;
            run.copy = { ...run.copy, clone: toClone(clone) };
            tell();
            if (clone.phase === "done") finish("done");
          },
          () => finish(),
        );
        run.stop = () => finish();
        if (there.state === "closed") finish();
      });
      if (result) return result;
      // A computer that ends each session at once must not get a new one without a pause.
      if (!run.over) await pause(run);
    }
    return "gone";
  }

  async function write(run: Run, reads: readonly Read[], cwd: string, subdirectory: string, base64: boolean): Promise<ProjectCopyFailure[]> {
    const failures: ProjectCopyFailure[] = [];
    for (const read of reads) {
      if ("reason" in read) {
        failures.push(read);
        continue;
      }
      const save = async (folder: string, relativePath: string) => {
        // The link can end between two files, and then no more of them may go.
        const { connection: there } = await engines.open(run.copy.environmentId);
        if (run.over) return;
        await there.call(WS_METHODS.projectsWriteFile, { cwd: id(folder), relativePath, contents: read.contents, ...(base64 ? { encoding: "base64" } : {}) });
      };
      try {
        // The project stays at the top of the repository when the clone does not have the folder.
        if (subdirectory) await save(`${cwd}/${subdirectory}`, read.path).catch(() => save(cwd, `${subdirectory}/${read.path}`));
        else await save(cwd, read.path);
      } catch {
        failures.push({ path: read.path, reason: "not_written" });
      }
    }
    return failures;
  }

  const runOf = (environmentId: string, clone: string) => {
    const run = runs.get(keyOf(environmentId, clone));
    if (!run) throw new LocalChatError("not_found", "There is no such copy.");
    return run;
  };

  return {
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
      // The files go as they are now, and not as they are when the clone ends.
      const reads = await Promise.all(
        paths.map(async (relativePath): Promise<Read> => {
          try {
            const read = await connection.call(WS_METHODS.projectsReadFile, { cwd: id(root), relativePath, ...(base64 ? { encoding: "base64" } : {}) });
            // A link that leads out of the project would take a file that the list does not show.
            if (read.readOnly) return { path: relativePath, reason: "not_read" };
            return read.truncated ? { path: relativePath, reason: "too_large" } : { path: relativePath, contents: base64 ? read.contents : withMark(read) };
          } catch {
            return { path: relativePath, reason: "not_read" };
          }
        }),
      );
      const { connection: there } = await engines.open(environmentId);
      const earlier = await readClones(there);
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
        copy: { environmentId, computer: engine.name || config.environment.label, clone, files: reads.length ? "waiting" : "none", failures: [], linked: true },
        over: false,
        stop: () => {},
      };
      const key = keyOf(environmentId, started.projectId);
      const old = runs.get(key);
      if (old) end(old);
      runs.set(key, run);
      tell();
      void (async () => {
        const result = await follow(run, earlier.find(({ projectId }) => projectId === started.projectId)?.startedAt);
        if (run.over) return;
        if (result === "gone") runs.delete(key);
        else if (result === "not_linked") run.copy = { ...run.copy, linked: false };
        else if (reads.length) {
          run.copy = { ...run.copy, files: "copying" };
          tell();
          const failures = await write(run, reads, started.cwd, subdirectory, base64);
          if (run.over) return;
          run.copy = { ...run.copy, files: failures.length ? "failed" : "done", failures };
        }
        run.over = true;
        tell();
      })();
      return { environmentId, id: started.projectId };
    },

    async cancel(environmentId, clone) {
      runOf(environmentId, clone);
      const { connection: there } = await engines.open(environmentId);
      return (await there.call(WS_METHODS.projectCloneCancel, { projectId: id(clone) })).applied;
    },

    async retry(environmentId, clone) {
      runOf(environmentId, clone);
      const { connection: there } = await engines.open(environmentId);
      return (await there.call(WS_METHODS.projectCloneRetry, { projectId: id(clone) })).applied;
    },

    async dismiss(environmentId, clone) {
      const run = runOf(environmentId, clone);
      if (!run.over) {
        const { connection: there } = await engines.open(environmentId);
        // The list there is the truth: another window can start the clone again, or remove it. Without `force`, T3 refuses a project that has chats.
        const now = (await readClones(there)).find(({ projectId }) => projectId === clone);
        if (now && now.phase !== "failed" && now.phase !== "cancelled") throw invalid("The copy still runs.");
        if (now) await there.call(WS_METHODS.projectsMutate, { type: "project.delete", commandId: newCommandId(), projectId: id(clone) });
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
