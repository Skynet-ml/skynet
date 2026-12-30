/** The pull requests of every project: the list, one with its diff, and the changes that the user makes on the host. */
import type { Context } from "./context.ts";
import { unknownKind } from "./ids.ts";
import {
  allowedPullRequestMergeMethods,
  allowedPullRequestUpdateMethods,
  canPerformPullRequestAction,
  id,
  WS_METHODS,
  type RpcInput,
  type RpcSuccess,
} from "./t3.ts";
import {
  LocalChatError,
  type HostedPull,
  type PullAddress,
  type PullHostAction,
  type PullLineComment,
  type PullMergeMethod,
  type PullRemark,
  type PullReview,
  type PullReviewsApi,
  type PullTimelineItem,
  type PullVerdict,
} from "./types.ts";

type Detail = RpcSuccess<typeof WS_METHODS.pullRequestsDetail>;
type Activity = RpcSuccess<typeof WS_METHODS.pullRequestsActivity>;
type Entry = RpcSuccess<typeof WS_METHODS.pullRequestsList>["entries"][number];
type Position = RpcInput<typeof WS_METHODS.pullRequestsSubmitReview>["comments"][number]["position"];

const ACTIONS: readonly PullHostAction[] = [
  "ready", "draft", "close", "reopen", "delete-branch", "update-branch", "enable-auto-merge", "disable-auto-merge", "revert", "approve-workflows",
];
const VERDICTS: readonly PullVerdict[] = ["comment", "approve", "request-changes"];
/** T3 asks each host for this many. The list holds the open ones first. */
const LIMITS = { open: 100, merged: 50, closed: 50 } as const;
const STATS_LIMIT = 500;
/** Stops a host that always gives a next page. */
const MAX_PAGES = 10;
const ADDRESS = /^\/(.+?)\/(?:-\/)?(?:pull|pulls|merge_requests)\/(\d+)(?:\/.*)?$/;
const KEY = /^[^/\s]+(?:\/[^/\s]+)+$/;

const invalid = (message: string) => new LocalChatError("invalid", message);

export function toPullRef(pull: PullAddress) {
  const { project, host, repository, number } = pull;
  if (typeof project !== "string" || !project || typeof host !== "string" || !host || typeof repository !== "string" || !KEY.test(repository)) {
    throw invalid("The pull request needs a project, a host and a repository.");
  }
  if (!Number.isSafeInteger(number) || number < 1) throw invalid("The number of a pull request is a positive whole number.");
  return { projectId: id<Detail["projectId"]>(project), host, repository, number };
}

/** T3 also names a deleted account "ghost", as GitHub does. */
const nameOf = (actor: { readonly login: string } | null | undefined) => actor?.login ?? "ghost";
const text = (value: unknown): string => {
  if (typeof value !== "string" || !value.trim()) throw invalid("The text is empty.");
  return value;
};
const one = <T extends string>(value: unknown, all: readonly T[]): T => {
  if (!all.includes(value as T)) throw invalid(`Unknown value ${JSON.stringify(value)}.`);
  return value as T;
};
const time = (item: { readonly createdAt: string }) => Date.parse(item.createdAt);

/** T3's own rule: a cancelled check fails too. */
function checksOf(checks: Detail["checks"]): HostedPull["checks"] {
  const statuses = new Set(checks.map((check) => check.status));
  if (statuses.has("failure") || statuses.has("cancelled")) return "failing";
  if (statuses.has("pending") || statuses.has("action-required")) return "pending";
  return statuses.has("success") ? "passing" : "none";
}

function toVerdict(state: string | null): PullVerdict {
  switch (state?.trim().toLowerCase().replaceAll("_", "-")) {
    case "approved":
      return "approve";
    case "changes-requested":
      return "request-changes";
    default:
      return "comment";
  }
}

const toPosition = (at: { readonly kind: PullLineComment["kind"]; readonly oldLine?: number; readonly newLine?: number }): Position => {
  const line = (value: number | undefined) => {
    if (!Number.isSafeInteger(value) || value! < 1) throw invalid("A line comment needs a line number.");
    return value!;
  };
  switch (at.kind) {
    case "added":
      return { kind: "added", newLine: line(at.newLine) };
    case "deleted":
      return { kind: "deleted", oldLine: line(at.oldLine) };
    case "context":
      return { kind: "context", oldLine: line(at.oldLine), newLine: line(at.newLine), side: "right" };
    default:
      throw invalid("Unknown line kind.");
  }
};

export function createPullReviews({ connection, shell }: Context): PullReviewsApi {
  const toPull = (entry: Entry, viewers: Readonly<Record<string, string>>): HostedPull => ({
    project: entry.projectId,
    host: entry.host,
    repository: entry.repository,
    number: entry.number,
    folder: shell.folderPath(entry.projectId),
    title: entry.title,
    url: entry.url,
    author: nameOf(entry.author),
    state: entry.state,
    isDraft: entry.isDraft,
    headBranch: entry.headBranch,
    baseBranch: entry.baseBranch,
    additions: entry.additions,
    deletions: entry.deletions,
    updatedAt: entry.updatedAt,
    mine: entry.author !== null && entry.author.login === (entry.viewer ?? viewers[entry.host]),
    reviewRequested: entry.viewerReviewRequested,
    review: entry.reviewDecision ?? "none",
    checks: entry.checksState ?? "none",
    mergeability: entry.mergeability,
  });

  /** The list has no line counts. T3 reads them in a second call; without them the pulls still show. */
  async function withStats(entries: readonly Entry[]): Promise<readonly Entry[]> {
    const keyOf = (entry: { readonly projectId: string; readonly repository: string; readonly number: number }) => `${entry.projectId} ${entry.repository} ${entry.number}`;
    const counts = new Map<string, { additions: number; deletions: number }>();
    for (let from = 0; from < entries.length; from += STATS_LIMIT) {
      const refs = entries.slice(from, from + STATS_LIMIT).map(({ projectId, host, repository, number }) => ({ projectId, host, repository, number }));
      const { stats } = await connection.call(WS_METHODS.pullRequestsListStats, { refs }).catch((error: LocalChatError) => {
        if (error.code === "disconnected") throw error;
        return { stats: [] };
      });
      for (const stat of stats) counts.set(keyOf(stat), stat);
    }
    return entries.map((entry) => ({ ...entry, ...(({ additions, deletions }) => ({ additions, deletions }))(counts.get(keyOf(entry)) ?? entry) }));
  }

  async function readPatch(ref: ReturnType<typeof toPullRef>) {
    const parts: string[] = [];
    const omitted: Array<{ path: string; additions: number; deletions: number }> = [];
    let cut = false;
    let cursor: string | null = null;
    for (let page = 0; page < MAX_PAGES; page++) {
      const { baseUrl, authorization } = connection.http;
      const response = await fetch(new URL("/api/pull-requests/diff", baseUrl), {
        method: "POST",
        headers: { authorization, "content-type": "application/json" },
        body: JSON.stringify({ ...ref, ...(cursor !== null ? { cursor } : {}) }),
      }).catch((cause: unknown) => {
        throw new LocalChatError("disconnected", "The T3 server did not send the diff.", { cause });
      });
      if (!response.ok) {
        await response.body?.cancel();
        throw new LocalChatError("refused", `The host did not send the diff (${response.status}).`);
      }
      const diff = (await response.json()) as { patch: string; truncated: boolean; nextCursor: string | null; omittedFileStats?: typeof omitted };
      parts.push(diff.patch);
      omitted.push(...(diff.omittedFileStats ?? []).map(({ path, additions, deletions }) => ({ path, additions, deletions })));
      cut = diff.truncated;
      cursor = diff.nextCursor;
      if (cursor === null) break;
    }
    return { patch: parts.filter(Boolean).join("\n"), patchCut: cut || cursor !== null, omitted };
  }

  const toRemark = (comment: { readonly id: string; readonly author: { readonly login: string } | null; readonly body: string; readonly createdAt: string }): PullRemark => ({
    id: comment.id,
    author: nameOf(comment.author),
    body: comment.body,
    createdAt: comment.createdAt,
  });

  async function toEvents(ref: ReturnType<typeof toPullRef>, activity: Activity): Promise<PullTimelineItem[]> {
    const threads = await Promise.all(
      activity.reviewThreads.map(async (thread): Promise<PullTimelineItem[]> => {
        const comments = [...thread.comments];
        let cursor = thread.nextCommentsCursor ?? null;
        for (let page = 0; cursor && page < MAX_PAGES; page++) {
          const more = await connection.call(WS_METHODS.pullRequestsThreadComments, { ...ref, threadId: thread.id, cursor });
          comments.push(...more.comments);
          cursor = more.nextCursor;
        }
        const [first] = comments;
        if (!first) return [];
        return [{ kind: "thread", id: thread.id, createdAt: first.createdAt, path: thread.path, line: thread.line, resolved: thread.isResolved, comments: comments.map(toRemark) }];
      }),
    );
    const inThreads = new Set(activity.reviewThreads.flatMap((thread) => thread.comments.map((comment) => comment.id)));
    const comments = [...activity.comments, ...(activity.overviewThreads ?? []).flatMap((thread) => thread.comments.map((comment) => ({ ...comment, kind: "issue-comment" as const, reviewState: null })))];
    const remarks = comments.flatMap((comment): PullTimelineItem[] => {
      if (inThreads.has(comment.id)) return [];
      const { kind } = comment;
      switch (kind) {
        case "review":
          return [{ kind: "review", verdict: toVerdict(comment.reviewState), ...toRemark(comment) }];
        case "issue-comment":
        case "review-comment":
          return [{ kind: "comment", ...toRemark(comment) }];
        default:
          unknownKind("pull request comment", kind);
          return [];
      }
    });
    const commits = activity.commits.map((commit): PullTimelineItem => ({
      kind: "commit",
      id: commit.oid,
      author: nameOf(commit.authors?.[0]),
      title: commit.messageHeadline,
      createdAt: commit.committedDate,
    }));
    return [...remarks, ...commits, ...threads.flat()].sort((a, b) => time(a) - time(b));
  }

  async function readViewed(ref: ReturnType<typeof toPullRef>, detail: Detail): Promise<PullReview["viewed"]> {
    if (!detail.capabilities.viewedFiles) return {};
    const { files } = await connection.call(WS_METHODS.pullRequestsFilesViewed, ref);
    return Object.fromEntries(files.flatMap(({ path, state }) => (state === "unviewed" ? [] : [[path, state === "viewed" ? "yes" : "changed"] as const])));
  }

  const act = async (pull: PullAddress, input: Omit<RpcInput<typeof WS_METHODS.pullRequestsRunAction>, "projectId" | "repository" | "number">) => {
    await connection.call(WS_METHODS.pullRequestsRunAction, { ...toPullRef(pull), ...input });
  };
  const at = (head: string | null) => (typeof head === "string" && head ? { expectedHeadSha: head } : {});

  return {
    async list() {
      await shell.ready();
      const pages = await Promise.all(
        (["open", "merged", "closed"] as const).map((state) => connection.call(WS_METHODS.pullRequestsList, { state, involvement: "all", limit: LIMITS[state] })),
      );
      const seen = new Set<string>();
      // Two folders of one repository give the same pull request twice.
      const entries = pages.flatMap((page) => page.entries).filter((entry) => !seen.has(entry.url) && seen.add(entry.url));
      const viewers = Object.assign({}, ...pages.map((page) => page.viewers)) as Record<string, string>;
      const failures = new Map<string, string>();
      for (const page of pages) {
        for (const error of page.errors) failures.set(error.projectTitle, error.message);
        for (const provider of page.providers) if (!provider.configured && provider.projectCount > 0) failures.set(provider.host, provider.detail ?? "");
      }
      return { pulls: (await withStats(entries)).map((entry) => toPull(entry, viewers)), failures: [...failures].map(([where, reason]) => ({ where, reason })) };
    },

    async locate(url, chatId) {
      await shell.ready();
      const address = URL.canParse(url) ? new URL(url) : undefined;
      const match = address?.protocol === "https:" || address?.protocol === "http:" ? ADDRESS.exec(address.pathname) : null;
      if (!address || !match) throw invalid("This is not the address of a pull request.");
      const host = address.hostname.toLowerCase();
      const repository = match[1]!;
      const project = shell.projectIdForRepository(host, repository) ?? (chatId !== undefined ? shell.thread(chatId).projectId : undefined);
      if (!project) throw new LocalChatError("not_found", "No project reads this repository.");
      return { project, host, repository, number: Number(match[2]) };
    },

    async get(pull, fresh) {
      await shell.ready();
      const ref = toPullRef(pull);
      if (fresh) await connection.call(WS_METHODS.pullRequestsInvalidate, { reference: ref });
      const [detail, activity, patch] = await Promise.all([
        connection.call(WS_METHODS.pullRequestsDetail, ref),
        connection.call(WS_METHODS.pullRequestsActivity, ref),
        readPatch(ref),
      ]);
      const [events, viewed] = await Promise.all([toEvents(ref, activity), readViewed(ref, detail)]);
      const open = detail.state === "open";
      return {
        pull: {
          ...pull,
          folder: shell.folderPath(pull.project),
          title: detail.title,
          url: detail.url,
          author: nameOf(detail.author),
          state: detail.state,
          isDraft: detail.isDraft,
          headBranch: detail.headBranch,
          baseBranch: detail.baseBranch,
          additions: detail.additions,
          deletions: detail.deletions,
          updatedAt: detail.updatedAt,
          mine: detail.author !== null && detail.author.login === detail.viewer,
          review: detail.reviewDecision ?? "none",
          checks: checksOf(detail.checks),
          mergeability: detail.mergeability,
        },
        body: detail.body,
        head: detail.headSha ?? null,
        checks: detail.checks.map(({ name, status, description, url }) => ({ name, status, description, url })),
        events,
        behindBy: open && detail.baseComparison === "behind" ? (detail.behindBy ?? 1) : 0,
        autoMerge: open && detail.autoMergeEnabled === true,
        mergeMethods: allowedPullRequestMergeMethods(detail),
        actions: ACTIONS.filter((action) => canPerformPullRequestAction(detail, action)),
        // T3 leaves out the rights that a host does not report. They are given.
        verdicts: open ? VERDICTS.filter((verdict) => detail.capabilities.review.verdicts.includes(verdict) && (detail.viewerPermissions.verdicts?.includes(verdict) ?? true)) : [],
        canMerge: canPerformPullRequestAction(detail, "merge"),
        ...patch,
        viewed,
      };
    },

    watch(onChange, onError) {
      return connection.subscribe(
        WS_METHODS.pullRequestsSubscribeRefreshes,
        () => ({ scoped: true }),
        (signal) => {
          const reference = typeof signal === "number" ? undefined : signal.scope?.reference;
          onChange({ repository: reference?.repository ?? null, number: reference?.number ?? null });
        },
        onError,
      );
    },

    async merge(pull, { method, head }) {
      await act(pull, { action: "merge", mergeMethod: one<PullMergeMethod>(method, ["merge", "squash", "rebase", "fast-forward"]), ...at(head) });
    },

    async run(pull, { action, head }) {
      one(action, ACTIONS);
      if (action !== "update-branch" && action !== "enable-auto-merge") return act(pull, { action });
      const detail = await connection.call(WS_METHODS.pullRequestsDetail, toPullRef(pull));
      const [updateMethod] = allowedPullRequestUpdateMethods(detail);
      const [mergeMethod] = allowedPullRequestMergeMethods(detail);
      if (action === "update-branch") return act(pull, { action, ...(updateMethod ? { updateMethod } : {}) });
      return act(pull, { action, ...(mergeMethod ? { mergeMethod } : {}), ...at(head) });
    },

    async comment(pull, body) {
      await connection.call(WS_METHODS.pullRequestsComment, { ...toPullRef(pull), body: text(body) });
    },

    async reply(pull, thread, body) {
      await connection.call(WS_METHODS.pullRequestsReplyToThread, { ...toPullRef(pull), threadId: text(thread), body: text(body) });
    },

    async setResolved(pull, thread, resolved) {
      await connection.call(WS_METHODS.pullRequestsSetThreadResolution, { ...toPullRef(pull), threadId: text(thread), resolved });
    },

    async setViewed(pull, path, viewed) {
      await connection.call(WS_METHODS.pullRequestsSetFilesViewed, { ...toPullRef(pull), files: [{ path: text(path), viewed }] });
    },

    async submitReview(pull, { verdict, body, head, comments }) {
      const ref = toPullRef(pull);
      if (typeof body !== "string" || !Array.isArray(comments)) throw invalid("A review needs a text and a list of comments.");
      const drafts = (comments as readonly PullLineComment[]).map((comment) => ({
        path: text(comment.path),
        body: text(comment.body),
        position: toPosition(comment),
        ...(comment.start ? { startPosition: toPosition(comment.start) } : {}),
      }));
      one(verdict, VERDICTS);
      // A host without ranges gets the comment on the last line.
      const ranges = drafts.some((draft) => "startPosition" in draft) && (await connection.call(WS_METHODS.pullRequestsDetail, ref)).capabilities.review.rangeComment === true;
      await connection.call(WS_METHODS.pullRequestsSubmitReview, {
        ...ref,
        ...at(head),
        verdict,
        body,
        comments: ranges ? drafts : drafts.map(({ path, body: remark, position }) => ({ path, body: remark, position })),
      });
    },
  };
}
