/** Git actions in the chat's folder: status, branches, pull, and commit, push and pull request as one action. */
import { basename, join } from "node:path";
import { chatFolder, repositoryFolder } from "./chat-folder.ts";
import type { Context } from "./context.ts";
import { WS_METHODS, id, type RpcInput, type RpcStreamValue } from "./t3.ts";
import { LocalChatError, type GitApi, type GitRunEvent, type GitStatus, type RepositoryGitStatus } from "./types.ts";
import { repositoriesBelow } from "./worktree-files.ts";

type StatusEvent = RpcStreamValue<typeof WS_METHODS.subscribeVcsStatus>;
type Local = Extract<StatusEvent, { _tag: "snapshot" }>["local"];
type Remote = Extract<StatusEvent, { _tag: "snapshot" }>["remote"];
type ActionEvent = RpcStreamValue<typeof WS_METHODS.gitRunStackedAction>;

function toStatus(local: Local, remote: Remote): GitStatus {
  return {
    isRepository: local.isRepo,
    hasRemote: local.hasPrimaryRemote,
    branch: local.refName,
    isDefaultBranch: local.isDefaultRef,
    files: local.workingTree.files.map(({ path, insertions, deletions }) => ({ path, added: insertions, removed: deletions })),
    remote: remote && {
      hasUpstream: remote.hasUpstream,
      ahead: remote.aheadCount,
      behind: remote.behindCount,
      aheadOfDefault: remote.aheadOfDefaultCount ?? null,
      pullRequest: remote.pr && { number: remote.pr.number, title: remote.pr.title, url: remote.pr.url, state: remote.pr.state, isDraft: remote.pr.isDraft === true },
    },
  };
}

function toEvent(event: ActionEvent): GitRunEvent | null {
  switch (event.kind) {
    case "phase_started":
      return { type: "phase", phase: event.phase };
    case "hook_output":
      return { type: "output", text: event.text };
    case "action_failed":
      return { type: "failed", phase: event.phase, message: event.message };
    case "action_finished": {
      const { branch, commit, push, pr } = event.result;
      return {
        type: "done",
        branch: branch.name ?? push.branch ?? null,
        commit: commit.status === "created" ? (commit.commitSha ?? null) : null,
        pushed: push.status === "pushed",
        pullRequest: pr.url ? { url: pr.url, number: pr.number ?? null, created: pr.status === "created" } : null,
      };
    }
    default:
      return null;
  }
}

export function createGit(context: Context): GitApi {
  const { connection, shell } = context;
  const watchFolder = (cwd: string, onChange: (status: GitStatus) => void, onError: (error: LocalChatError) => void) => {
    let local: Local | undefined;
    let remote: Remote = null;
    const watched = (context.watchedFolders ??= new Map());
    watched.set(cwd, (watched.get(cwd) ?? 0) + 1);
    const stop = connection.subscribe(
      WS_METHODS.subscribeVcsStatus,
      () => ({ cwd }),
      (event) => {
        if (event._tag !== "remoteUpdated") local = event.local;
        if (event._tag !== "localUpdated") remote = event.remote;
        if (local) onChange(toStatus(local, remote));
      },
      onError,
    );
    let stopped = false;
    return () => {
      if (stopped) return;
      stopped = true;
      const left = (watched.get(cwd) ?? 1) - 1;
      if (left) watched.set(cwd, left);
      else watched.delete(cwd);
      stop();
    };
  };
  /** T3 looks at a folder by itself only at times, and after a turn only at the folder of the chat. */
  const lookAgain = (cwd: string) =>
    void connection.call(WS_METHODS.vcsRefreshStatus, { cwd, localOnly: true, omitResult: true }).catch(() => {
      // The status that the page has stays. T3 reads it again later.
    });
  return {
    watchStatus(chatId, onChange, onError, repository) {
      let left = false;
      let stop = () => {};
      void repositoryFolder(context, chatId, repository).then((cwd) => {
        if (!left) stop = watchFolder(cwd, onChange, onError);
      }, onError);
      return () => {
        left = true;
        stop();
      };
    },

    watchRepositories(chatId, onChange, onError) {
      let left = false;
      let main: GitStatus | undefined;
      let folder = "";
      let stop = () => {};
      const below = new Map<string, { submodule: boolean; status?: GitStatus; stop: () => void }>();
      const tell = () => {
        // Not before every repository answered once: a list that grows would change what the page chooses.
        if (left || !main || [...below.values()].some(({ status }) => !status)) return;
        const nested = [...below].map(([path, { submodule, status }]): RepositoryGitStatus => ({ path, name: basename(path), submodule, status: status! }));
        onChange([{ path: "", name: basename(folder), submodule: false, status: main }, ...nested.sort((a, b) => (a.path < b.path ? -1 : 1))]);
      };
      const forget = (path: string) => {
        below.get(path)?.stop();
        below.delete(path);
      };
      const look = async (cwd: string) => {
        const found = await repositoriesBelow(cwd);
        if (left) return;
        for (const path of [...below.keys()]) if (!found.some((repository) => repository.path === path)) forget(path);
        for (const { path, submodule } of found) {
          const known = below.get(path);
          if (known) {
            known.submodule = submodule;
            lookAgain(join(cwd, path));
            continue;
          }
          const entry: { submodule: boolean; status?: GitStatus; stop: () => void } = { submodule, stop: () => {} };
          below.set(path, entry);
          entry.stop = watchFolder(
            join(cwd, path),
            (status) => {
              entry.status = status;
              tell();
            },
            (error) => {
              // A lost connection comes back by itself. After another error the next look tries this repository again.
              if (error.code === "disconnected" || below.get(path) !== entry) return;
              forget(path);
              tell();
            },
          );
        }
        tell();
      };
      void chatFolder(context, chatId).then((cwd) => {
        if (left) return;
        folder = cwd;
        let looking: Promise<void> | null = null;
        let again = false;
        const lookOnce = () => {
          if (looking) return void (again = true);
          looking = look(cwd).finally(() => {
            looking = null;
            const repeat = again && !left;
            again = false;
            if (repeat) lookOnce();
          });
        };
        const stopStatus = watchFolder(
          cwd,
          (status) => {
            main = status;
            // A new or removed repository also changes the files of the folder around it.
            lookOnce();
          },
          onError,
        );
        const chatStatus = () => [...shell.threads()].find((thread) => thread.id === chatId)?.status;
        let last = chatStatus();
        // The end of a turn: it can change a nested repository and nothing in the folder around it.
        const stopChat = shell.onChange(
          () => {
            const now = chatStatus();
            if (now === last) return;
            last = now;
            lookOnce();
          },
          () => {}, // The status stream tells about the same lost connection.
        );
        stop = () => {
          stopStatus();
          stopChat();
        };
      }, onError);
      return () => {
        left = true;
        stop();
        for (const path of [...below.keys()]) forget(path);
      };
    },

    async run({ chatId, repository, action, message, newBranch, expectedBranch, files }, onEvent) {
      const cwd = await repositoryFolder(context, chatId, repository);
      const main = await chatFolder(context, chatId);
      if (connection.state !== "connected") throw new LocalChatError("disconnected", "The T3 server is not connected.");
      if (files?.length === 0) throw new LocalChatError("invalid", "Choose at least one file, or leave the list out for all files.");
      const input: RpcInput<typeof WS_METHODS.gitRunStackedAction> = {
        actionId: id(crypto.randomUUID()),
        cwd,
        action,
        threadId: id(chatId),
        ...(message ? { commitMessage: message } : {}),
        ...(newBranch ? { featureBranch: true } : {}),
        ...(expectedBranch ? { expectedBranch: id(expectedBranch) } : {}),
        ...(files ? { filePaths: files } : {}),
      };
      let sent = false;
      let over = false;
      const finish = (event: GitRunEvent) => {
        if (over) return;
        over = true;
        onEvent(event);
        // Not at once: `subscribe` gives the function below only after this call can run.
        queueMicrotask(() => stop());
      };
      const stop = connection.subscribe(
        WS_METHODS.gitRunStackedAction,
        () => {
          // `subscribe` starts a stream again after a lost connection. A second commit or push must never start.
          if (sent) throw new LocalChatError("disconnected", "The connection ended during the Git action. Check the branch before you try again.");
          sent = true;
          return input;
        },
        (event) => {
          const item = toEvent(event);
          // A new commit of a submodule is a change in the repository around it.
          if (repository && (item?.type === "done" || item?.type === "failed")) lookAgain(main);
          if (item === null || over) return;
          if (item.type === "done" || item.type === "failed") finish(item);
          else onEvent(item);
        },
        (error) => finish({ type: "failed", phase: null, message: error.message }),
      );
      // The action goes on when the reader leaves: a stop in the middle can leave a commit without its push.
      return { detach: () => void (over = true) };
    },

    async createBranch(chatId, name) {
      await connection.call(WS_METHODS.vcsCreateRef, { cwd: await chatFolder(context, chatId), refName: id(name), switchRef: true });
    },

    async switchBranch(chatId, name) {
      const { refName } = await connection.call(WS_METHODS.vcsSwitchRef, { cwd: await chatFolder(context, chatId), refName: id(name) });
      return refName;
    },

    async pull(chatId, repository) {
      const { status } = await connection.call(WS_METHODS.vcsPull, { cwd: await repositoryFolder(context, chatId, repository) });
      // A new commit of a submodule is a change in the repository around it.
      if (repository) lookAgain(await chatFolder(context, chatId));
      return status === "pulled";
    },

    async init(chatId) {
      await connection.call(WS_METHODS.vcsInit, { cwd: await chatFolder(context, chatId) });
    },

    watchBranch: (cwd, onChange, onError) =>
      connection.subscribe(WS_METHODS.subscribeVcsBranch, () => ({ cwd }), ({ isRepo, refName }) => onChange({ isRepository: isRepo !== false, name: refName }), onError),

    async refreshBranch(cwd) {
      await connection.call(WS_METHODS.vcsRefreshBranch, { cwd });
    },
  };
}
