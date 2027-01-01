/** Clones of repositories. T3 runs Git on this computer, with the sign-in that Git already has. */
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";
import type { T3Connection } from "./connection.ts";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { getCloneDirectoryPath, id, WS_METHODS, type RpcInput, type RpcStreamValue, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type CloneSource, type ProjectsApi, type RepositoryClone } from "./types.ts";

type Snapshot = RpcStreamValue<typeof WS_METHODS.subscribeProjectClones>[number];
type Provider = RpcInput<typeof WS_METHODS.sourceControlLookupRepository>["provider"];
type ClonesApi = Pick<ProjectsApi, "lookupRepository" | "cloneSettings" | "changeCloneSettings" | "cloneFolder" | "clone" | "cancelClone" | "retryClone" | "removeClone" | "watchClones">;

const invalid = (message: string) => new LocalChatError("invalid", message);

export function text(value: unknown, what: string): string {
  // Git reads a value with a dash at the start as an option.
  if (typeof value !== "string" || !value.trim() || value.length > 4096 || /[\0-\x1f]/.test(value) || value.trim().startsWith("-")) throw invalid(`The ${what} is not valid.`);
  return value.trim();
}

function toProvider(service: unknown): Provider {
  if (typeof service !== "string" || !/^[a-z][a-z0-9-]{0,63}$/.test(service)) throw invalid("The name of the service is not valid.");
  return id<Provider>(service);
}

export const toClone = (clone: Snapshot): RepositoryClone => ({
  id: clone.projectId,
  folder: clone.destinationPath,
  name: clone.repository?.nameWithOwner ?? clone.destinationPath.split("/").findLast(Boolean) ?? clone.destinationPath,
  phase: clone.phase,
  stage: clone.stage,
  percent: clone.percent,
  stalled: clone.stalled === true,
  error: clone.error,
});

const toSettings = (settings: RpcSuccess<typeof WS_METHODS.serverGetSettings>) => {
  const base = settings.addProjectBaseDirectory.trim();
  const folder = base === "~" || base.startsWith("~/") ? join(homedir(), base.slice(1)) : base;
  return { folder: isAbsolute(folder) ? folder : null, byOwner: settings.ghqCloneLayout };
};

/** The clones that T3 shows now. */
export function readClones(connection: T3Connection): Promise<readonly Snapshot[]> {
  return new Promise((resolve, reject) => {
    const stop = connection.subscribe(WS_METHODS.subscribeProjectClones, () => ({}), (all) => { queueMicrotask(() => stop()); resolve(all); }, reject);
  });
}

export function createClones({ connection }: Context): ClonesApi {
  async function destination(source: CloneSource): Promise<string> {
    const folder = text(source.folder, "folder");
    if (!isAbsolute(folder)) throw invalid("The folder is not a full path.");
    const url = text(source.url, "address of the repository");
    const { byOwner } = toSettings(await connection.call(WS_METHODS.serverGetSettings, {}));
    const name = source.name === undefined ? getCloneDirectoryPath(url, byOwner, source.repository ?? url) : text(source.name, "folder name");
    // The parts must stay inside the folder that the user picked.
    if (!name || name.split("/").some((part) => part === "" || part === "." || part === "..")) throw invalid("The folder name is not valid.");
    return join(folder, name);
  }

  return {
    async lookupRepository({ service, repository }) {
      const found = await connection.call(WS_METHODS.sourceControlLookupRepository, { provider: toProvider(service), repository: id(text(repository, "repository")) });
      return { name: found.nameWithOwner, url: found.url, sshUrl: found.sshUrl };
    },

    async cloneSettings() {
      return toSettings(await connection.call(WS_METHODS.serverGetSettings, {}));
    },

    async changeCloneSettings({ folder, byOwner }) {
      const path = folder === undefined ? undefined : text(folder, "folder");
      if (path !== undefined && !isAbsolute(path)) throw invalid("The folder is not a full path.");
      if (byOwner !== undefined && typeof byOwner !== "boolean") throw invalid("The value is true or false.");
      return toSettings(
        await connection.call(WS_METHODS.serverUpdateSettings, {
          patch: { ...(path === undefined ? {} : { addProjectBaseDirectory: path }), ...(byOwner === undefined ? {} : { ghqCloneLayout: byOwner }) },
        }),
      );
    },

    cloneFolder: destination,

    async clone(source) {
      const path = await destination(source);
      const started = await connection.call(WS_METHODS.projectCloneStart, {
        projectId: id(crypto.randomUUID()),
        title: id(path.split("/").at(-1) ?? path),
        createdAt: id(new Date().toISOString()),
        ...(source.service === undefined ? {} : { provider: toProvider(source.service) }),
        ...(source.repository === undefined ? {} : { repository: id(text(source.repository, "repository")) }),
        // T3 takes the service's own answer when it has a repository, and an address in all other cases.
        ...(source.service !== undefined && source.repository !== undefined ? {} : { remoteUrl: id(text(source.url, "address of the repository")) }),
        destinationPath: id(path),
      });
      return { id: started.projectId, folder: started.cwd };
    },

    async cancelClone(clone) {
      return (await connection.call(WS_METHODS.projectCloneCancel, { projectId: id(clone) })).applied;
    },

    async retryClone(clone) {
      return (await connection.call(WS_METHODS.projectCloneRetry, { projectId: id(clone) })).applied;
    },

    async removeClone(clone) {
      // The answer names any project, and this call must only clear a clone that did not end well.
      const clones = await readClones(connection);
      if (!clones.some((one) => one.projectId === clone && (one.phase === "failed" || one.phase === "cancelled"))) throw invalid("Only a clone that failed or stopped can go.");
      // Without `force`, T3 refuses a project that has chats.
      await connection.call(WS_METHODS.projectsMutate, { type: "project.delete", commandId: newCommandId(), projectId: id(clone) });
    },

    watchClones: (onValue, onError) => connection.subscribe(WS_METHODS.subscribeProjectClones, () => ({}), (clones) => onValue(clones.map(toClone)), onError),
  };
}
