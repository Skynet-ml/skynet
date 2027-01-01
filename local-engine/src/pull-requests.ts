/** The pull requests of a chat: link, unlink and watch. T3 tells the CLI when a watched one changes. */
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import {
  WS_METHODS,
  id,
  pullRequestAuthorPriority,
  pullRequestListLines,
  pullRequestMergeReadinessTier,
  resolveThreadCurrentPullRequestLink,
  resolveThreadPullRequestChains,
} from "./t3.ts";
import { LocalChatError, type LinkedPullRequest, type PullRequestsApi } from "./types.ts";

type Line = ReturnType<typeof pullRequestListLines>[number];

/** GitHub, Gitea and GitLab addresses. T3 checks the rest. */
const ADDRESS = /^\/(.+?)\/(?:-\/)?(?:pull|pulls|merge_requests)\/(\d+)(?:\/.*)?$/;

function parse(url: string) {
  const address = URL.canParse(url) ? new URL(url) : undefined;
  const match = address?.protocol === "https:" || address?.protocol === "http:" ? ADDRESS.exec(address.pathname) : null;
  if (!address || !match) throw new LocalChatError("invalid", "This is not the address of a pull request.");
  return {
    key: { host: address.host.toLowerCase(), repository: match[1]!.toLowerCase(), number: Number(match[2]) },
    url: `${address.origin}${address.pathname}`,
  };
}

const toLinked = ({ link, chainKey, depth, stack }: Line, current: boolean): LinkedPullRequest => ({
  repository: link.repository,
  number: link.number,
  url: link.url,
  title: link.snapshot?.title ?? null,
  state: link.snapshot?.state ?? null,
  isDraft: link.snapshot?.isDraft === true,
  branch: link.snapshot?.headBranch ?? null,
  checks: link.snapshot?.state === "open" ? (link.snapshot.checksState ?? null) : null,
  review: link.snapshot?.reviewDecision ?? null,
  author: link.snapshot?.author?.login ?? null,
  additions: link.snapshot?.additions ?? null,
  deletions: link.snapshot?.deletions ?? null,
  current,
  // T3 ranks a link that it did not read yet as an open one.
  blockedRank: pullRequestAuthorPriority(link.snapshot ?? { state: "open" }),
  readyRank: pullRequestMergeReadinessTier(link.snapshot ?? { state: "open" }),
  stack: chainKey,
  depth,
  stackSize: stack?.size ?? null,
  watching: link.watch !== undefined,
});

export function createPullRequests({ connection, shell }: Context): PullRequestsApi {
  // T3 keeps a stack member that the user removed, with this source, so that it does not come back.
  const read = (chatId: string) => (shell.thread(chatId).pullRequests ?? []).filter((link) => link.source !== "stack-dismissed");
  const linkOf = async (chatId: string, url: string) => {
    await shell.ready();
    const { key } = parse(url);
    const link = read(chatId).find((entry) => entry.host === key.host && entry.repository.toLowerCase() === key.repository && entry.number === key.number);
    if (!link) throw new LocalChatError("not_found", "This pull request is not linked to the chat.");
    return { threadId: id<never>(chatId), commandId: newCommandId(), host: link.host, repository: link.repository, number: link.number };
  };

  return {
    watchLinks(chatId, onChange, onError) {
      let last = "";
      const emit = () => {
        try {
          const linked = read(chatId);
          const current = resolveThreadCurrentPullRequestLink(linked);
          const links = pullRequestListLines(resolveThreadPullRequestChains(linked)).map((line) => toLinked(line, line.link === current));
          const text = JSON.stringify(links);
          if (text !== last) onChange(links);
          last = text;
        } catch (error) {
          onError(error as LocalChatError);
        }
      };
      let left = false;
      let stop = () => {};
      void shell.ready().then(() => {
        if (left) return;
        stop = shell.onChange(emit, onError);
        emit();
      }, onError);
      return () => {
        left = true;
        stop();
      };
    },

    async link(chatId, address) {
      await shell.ready();
      shell.thread(chatId);
      const { key, url } = parse(address);
      await connection.command({ type: "thread.pull-request.link", commandId: newCommandId(), threadId: id(chatId), ...key, url, source: "manual" });
    },

    async unlink(chatId, url) {
      await connection.command({ type: "thread.pull-request.unlink", ...(await linkOf(chatId, url)) });
    },

    async setWatching(chatId, url, watching) {
      await connection.command({ type: "thread.pull-request.watch", ...(await linkOf(chatId, url)), watching });
    },

    async resolve(folder, reference) {
      const { pullRequest } = await connection.call(WS_METHODS.gitResolvePullRequest, { cwd: folder, reference });
      const { number, title, url, baseBranch, headBranch, state } = pullRequest;
      return { number, title, url, baseBranch, headBranch, state };
    },

    async prepare({ folder, reference, workspace }) {
      const { branch, worktreePath, isOnPullRequestHead } = await connection.call(WS_METHODS.gitPreparePullRequestThread, {
        cwd: folder,
        reference,
        mode: workspace === "folder" ? "local" : "worktree",
      });
      return { branch, worktreePath, onHead: isOnPullRequestHead };
    },
  };
}
