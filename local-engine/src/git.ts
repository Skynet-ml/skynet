/** Git actions in the chat's folder: status, branches, pull, and commit, push and pull request as one action. */
import { chatFolder } from "./chat-folder.ts";
import type { Context } from "./context.ts";
import { WS_METHODS, id, type RpcInput, type RpcStreamValue } from "./t3.ts";
import { LocalChatError, type GitApi, type GitRunEvent, type GitStatus } from "./types.ts";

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
  const { connection } = context;
  return {
    watchStatus(chatId, onChange, onError) {
      let local: Local | undefined;
      let remote: Remote = null;
      let left = false;
      let stop = () => {};
      void chatFolder(context, chatId).then((cwd) => {
        if (left) return;
        stop = connection.subscribe(
          WS_METHODS.subscribeVcsStatus,
          () => ({ cwd }),
          (event) => {
            if (event._tag !== "remoteUpdated") local = event.local;
            if (event._tag !== "localUpdated") remote = event.remote;
            if (local) onChange(toStatus(local, remote));
          },
          onError,
        );
      }, onError);
      return () => {
        left = true;
        stop();
      };
    },

    async run({ chatId, action, message, newBranch, expectedBranch, files }, onEvent) {
      const cwd = await chatFolder(context, chatId);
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

    async pull(chatId) {
      const { status } = await connection.call(WS_METHODS.vcsPull, { cwd: await chatFolder(context, chatId) });
      return status === "pulled";
    },

    async init(chatId) {
      await connection.call(WS_METHODS.vcsInit, { cwd: await chatFolder(context, chatId) });
    },
  };
}
