/** The pull requests of every project: the list, one with its diff, and the changes that the user makes on the host. */
import type { Context } from "./context.ts";
import { unknownKind } from "./ids.ts";
import { isPrivate, withoutPrivateLines } from "./private-files.ts";
import { projectSettings } from "./project-settings.ts";
import {
  allowedPullRequestMergeMethods,
  allowedPullRequestUpdateMethods,
  canEditPullRequestChangeRequest,
  canEditPullRequestComment,
  canPerformPullRequestAction,
  canReactPullRequestComment,
  canReactPullRequestDescription,
  id,
  pullRequestArtifactDocument,
  pullRequestStackMergeScope,
  WS_METHODS,
  type RpcInput,
  type RpcSuccess,
} from "./t3.ts";
import {
  LocalChatError,
  type HostedPull,
  type IssueReaction,
  type PullAddress,
  type PullChange,
  type PullHostAction,
  type PullLineComment,
  type PullMergeMethod,
  type PullGlance,
  type PullRemark,
  type PullReview,
  type PullReviewsApi,
  type PullStack,
  type PullTimelineItem,
  type PullVerdict,
} from "./types.ts";

type Detail = RpcSuccess<typeof WS_METHODS.pullRequestsDetail>;
type Activity = RpcSuccess<typeof WS_METHODS.pullRequestsActivity>;
type Comment = Activity["comments"][number];
type StackInput = RpcSuccess<typeof WS_METHODS.pullRequestsStack>;
type Entry = RpcSuccess<typeof WS_METHODS.pullRequestsList>["entries"][number];
type Position = RpcInput<typeof WS_METHODS.pullRequestsSubmitReview>["comments"][number]["position"];

const ACTIONS: readonly PullHostAction[] = [
  "ready", "draft", "close", "reopen", "delete-branch", "update-branch", "enable-auto-merge", "disable-auto-merge", "revert", "approve-workflows",
];
const REACTIONS: readonly IssueReaction["content"][] = ["thumbs-up", "thumbs-down", "laugh", "hooray", "confused", "heart", "rocket", "eyes"];
const METHODS: readonly PullMergeMethod[] = ["merge", "squash", "rebase", "fast-forward"];
const VERDICTS: readonly PullVerdict[] = ["comment", "approve", "request-changes"];
/** T3 asks each host for this many. The list holds the open ones first. */
const LIMITS = { open: 100, merged: 50, closed: 50 } as const;
const STATS_LIMIT = 500;
/** Stops a host that always gives a next page. */
const MAX_PAGES = 10;
const ADDRESS = /^\/(.+?)\/(?:-\/)?(?:pull|pulls|merge_requests|pull-requests|pullrequest)\/(\d+)(?:\/.*)?$/;
const COMMIT_ID = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
const CHANGES: Readonly<Record<PullChange, RpcInput<typeof WS_METHODS.pullRequestsDiffFileContents>["changeType"]>> = {
  edited: "change",
  renamed: "rename-changed",
  added: "new",
  removed: "deleted",
};
const LONGEST_QUERY = 100;
const KEY = /^[^/\s]+(?:\/[^/\s]+)+$/;

const invalid = (message: string) => new LocalChatError("invalid", message);

/** Where the pull request at a web address is. */
export function pullAt(url: string): Omit<PullAddress, "project"> | null {
  const address = URL.canParse(url) ? new URL(url) : undefined;
  const match = address?.protocol === "https:" || address?.protocol === "http:" ? ADDRESS.exec(address.pathname) : null;
  return address && match ? { host: address.host.toLowerCase(), repository: match[1]!, number: Number(match[2]) } : null;
}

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
/** The path of a file that the app may show. It never shows the lines of an environment file. */
const openPath = (value: unknown): string => {
  const path = text(value);
  if (isPrivate(path)) throw invalid("The app does not show this file.");
  return path;
};
const flag = (value: unknown): boolean => {
  if (typeof value !== "boolean") throw invalid("The value is true or false.");
  return value;
};
const toReactions = (reactions: Activity["reactions"]): readonly IssueReaction[] =>
  (reactions ?? []).map(({ content, count, actors, viewerHasReacted }) => ({ content, count, people: actors, mine: viewerHasReacted }));
const toLabels = (labels: Detail["labels"]) => labels.map(({ name, color }) => ({ name, color }));
const toMembership = (stack: Entry["stack"]) => (stack ? { number: stack.number, position: stack.position, size: stack.size } : null);
const time = (item: { readonly createdAt: string }) => Date.parse(item.createdAt);

const toChecks = (checks: Detail["checks"]) => checks.map(({ name, status, description, url }) => ({ name, status, description, url }));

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

const toT3Stack = (stack: Pick<PullStack, "number" | "layers">): NonNullable<StackInput> => ({
  id: String(stack.number),
  number: stack.number,
  url: "",
  base: id<NonNullable<StackInput>["base"]>(""),
  layers: stack.layers.map(({ number, isDraft, headBranch, state, head }) => ({ number, isDraft, headBranch: id<NonNullable<StackInput>["base"]>(headBranch), state, ...(head ? { headSha: head } : {}) })),
});

/** An anchor of a comment in one form: GitHub names a line comment in three ways. */
const plainAnchor = (hash: string) => hash.toLowerCase().replace(/^(?:r|discussion-diff-)(\d+)(?:[lr]\d+(?:-[lr]\d+)?)?$/, "discussion_r$1");
const anchorOf = (url: string | null | undefined) => (url && URL.canParse(url) ? plainAnchor(new URL(url).hash.slice(1)) : "");

/** The commit and the comment that a link to a pull request names. */
function subjectOf(link: string) {
  const { pathname, searchParams } = new URL(link);
  const oid = /\/(?:commits|changes)\/([a-f0-9]{40,64})\/?$/i.exec(pathname)?.[1] ?? (/\/diffs\/?$/.test(pathname) ? searchParams.get("commit_id") : null);
  const anchor = anchorOf(link);
  return { oid: oid?.toLowerCase() ?? null, anchor: /^(?:issuecomment-|pullrequestreview-|discussion_r|commitcomment-|event-|comment-|note_)\d+$/.test(anchor) ? anchor : null };
}

const EXCERPT_LENGTH = 280;

/** The first words of a comment, without its marks. */
function excerpt(body: string): string {
  const words = body
    .replace(/<!--[\s\S]*?-->|!\[[^\]]*\]\([^)]*\)|<\/?[a-z][^>]*>/gi, " ")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/^\s*(?:#{1,6}|>|[-*+]|\d+\.)\s+/gm, "")
    .replace(/\*\*|__|~~|`+/g, "")
    .replace(/\s+/g, " ")
    .trim();
  const letters = [...words];
  return letters.length > EXCERPT_LENGTH ? `${letters.slice(0, EXCERPT_LENGTH).join("").trimEnd()}…` : words;
}

function toSubject(activity: Activity, oid: string | null, anchor: string | null): PullGlance["subject"] {
  if (oid) {
    const commit = activity.commits.find((entry) => entry.oid.toLowerCase() === oid);
    return commit ? { kind: "commit", oid: commit.oid, title: commit.messageHeadline, author: commit.authors?.[0]?.login ?? null, createdAt: commit.committedDate } : null;
  }
  const inThreads = activity.reviewThreads.flatMap((thread) => thread.comments);
  const comment = activity.comments.find((entry) => anchorOf(entry.url) === anchor);
  const found =
    comment ??
    inThreads.find((entry) => anchorOf(entry.url) === anchor) ??
    // A review with no text of its own is its first line comment.
    inThreads.filter((entry) => entry.reviewUrl && anchorOf(entry.reviewUrl) === anchor).sort((a, b) => Date.parse(a.createdAt) - Date.parse(b.createdAt))[0];
  return found ? { kind: "comment", author: nameOf(found.author), createdAt: found.createdAt, review: comment?.reviewState ?? null, text: excerpt(found.body) } : null;
}

export function createPullReviews({ connection, shell }: Context): PullReviewsApi {
  const locate = async (url: string, chatId?: string) => {
    await shell.ready();
    const at = pullAt(url);
    if (!at) throw invalid("This is not the address of a pull request.");
    const { host, repository, number } = at;
    const project = shell.projectIdForRepository(host, repository) ?? (chatId !== undefined ? shell.thread(chatId).projectId : undefined);
    if (!project) throw new LocalChatError("not_found", "No project reads this repository.");
    return { project, host, repository, number, folder: shell.folderPath(project) };
  };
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
    labels: toLabels(entry.labels),
    stack: toMembership(entry.stack),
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

  /** With `path`: only that file, which the patch of all files left out. With `commit`: only the change of that commit. */
  async function readPatch(ref: ReturnType<typeof toPullRef>, only: { readonly path?: string; readonly commit?: string } = {}) {
    const parts: string[] = [];
    const omitted: Array<{ path: string; additions: number; deletions: number }> = [];
    let cut = false;
    let omittedReadable = false;
    let cursor: string | null = null;
    for (let page = 0; page < MAX_PAGES; page++) {
      const { baseUrl, authorization } = connection.http;
      const response = await fetch(new URL("/api/pull-requests/diff", baseUrl), {
        method: "POST",
        headers: { authorization, "content-type": "application/json" },
        body: JSON.stringify({ ...ref, ...only, ...(cursor !== null ? { cursor } : {}) }),
      }).catch((cause: unknown) => {
        throw new LocalChatError("disconnected", "The T3 server did not send the diff.", { cause });
      });
      if (!response.ok) {
        await response.body?.cancel();
        throw new LocalChatError("refused", `The host did not send the diff (${response.status}).`);
      }
      const diff = (await response.json()) as { patch: string; truncated: boolean; nextCursor: string | null; omittedFileStats?: typeof omitted; withheldFilesReadable?: boolean };
      if (page === 0) omittedReadable = diff.withheldFilesReadable === true;
      parts.push(withoutPrivateLines(diff.patch));
      omitted.push(...(diff.omittedFileStats ?? []).map(({ path, additions, deletions }) => ({ path, additions, deletions })));
      // T3 also says "truncated" when it left out complete files. Only a patch that ends inside a line lost its end.
      cut = diff.truncated && !diff.patch.endsWith("\n");
      cursor = diff.nextCursor;
      if (cursor === null) break;
    }
    return { patch: parts.filter(Boolean).join("\n"), patchCut: cut || cursor !== null, omitted, omittedReadable };
  }

  const toRemark = (detail: Detail, comment: Pick<Comment, "id" | "author" | "body" | "createdAt" | "kind" | "url" | "reactions" | "canEdit"> & { readonly reviewUrl?: string | null | undefined }): PullRemark => ({
    id: comment.id,
    author: nameOf(comment.author),
    body: comment.body,
    createdAt: comment.createdAt,
    url: comment.url,
    ...(comment.reviewUrl ? { reviewUrl: comment.reviewUrl } : {}),
    reactions: canReactPullRequestComment(detail, comment) ? toReactions(comment.reactions) : null,
    editAs: comment.kind !== "review" && canEditPullRequestComment(detail, comment) ? comment.kind : null,
  });

  async function toEvents(ref: ReturnType<typeof toPullRef>, detail: Detail, activity: Activity): Promise<PullTimelineItem[]> {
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
        return [{ kind: "thread", id: thread.id, createdAt: first.createdAt, path: thread.path, line: thread.line, resolved: thread.isResolved, comments: comments.map((comment) => toRemark(detail, { ...comment, kind: "review-comment" })) }];
      }),
    );
    const inThreads = new Set(activity.reviewThreads.flatMap((thread) => thread.comments.map((comment) => comment.id)));
    const comments = [...activity.comments, ...(activity.overviewThreads ?? []).flatMap((thread) => thread.comments.map((comment) => ({ ...comment, kind: "issue-comment" as const, reviewState: null })))];
    const remarks = comments.flatMap((comment): PullTimelineItem[] => {
      if (inThreads.has(comment.id)) return [];
      const { kind } = comment;
      switch (kind) {
        case "review":
          return [{ kind: "review", verdict: toVerdict(comment.reviewState), ...toRemark(detail, comment) }];
        case "issue-comment":
        case "review-comment":
          return [{ kind: "comment", ...toRemark(detail, comment) }];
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
  /** The method of the settings comes first, as T3 selects it. */
  async function mergeMethods(detail: Detail): Promise<readonly PullMergeMethod[]> {
    const allowed = allowedPullRequestMergeMethods(detail);
    const { mergeMethod } = await projectSettings(connection, detail.projectId);
    return mergeMethod !== null && allowed.includes(mergeMethod) ? [mergeMethod, ...allowed.filter((method) => method !== mergeMethod)] : allowed;
  }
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

    locate,

    async glance(url, chatId) {
      const ref = toPullRef(await locate(url, chatId));
      const { oid, anchor } = subjectOf(url);
      const [pull, activity] = await Promise.all([
        connection.call(WS_METHODS.pullRequestsPreview, ref),
        // The card also works without the comment or the commit.
        oid || anchor ? connection.call(WS_METHODS.pullRequestsActivity, ref).catch(() => null) : null,
      ]);
      return {
        repository: pull.repository,
        number: pull.number,
        title: pull.title,
        state: pull.state === "open" && pull.isDraft ? "draft" : pull.state,
        author: nameOf(pull.author),
        createdAt: pull.createdAt,
        subject: activity && toSubject(activity, oid, anchor),
      };
    },

    async summary(url, chatId) {
      const pull = await connection.call(WS_METHODS.pullRequestsSummary, toPullRef(await locate(url, chatId)));
      return { repository: pull.repository, number: pull.number, title: pull.title, state: pull.state === "open" && pull.isDraft ? "draft" : pull.state };
    },

    async checks(pull) {
      const now = await connection.call(WS_METHODS.pullRequestsChecks, toPullRef(pull));
      return now && { state: now.state, result: checksOf(now.checks), checks: toChecks(now.checks) };
    },

    async get(pull, fresh) {
      await shell.ready();
      const ref = toPullRef(pull);
      if (fresh) await connection.call(WS_METHODS.pullRequestsInvalidate, { reference: ref });
      const [detail, activity, patch] = await Promise.all([
        connection.call(WS_METHODS.pullRequestsDetail, ref),
        connection.call(WS_METHODS.pullRequestsActivity, ref),
        // T3 also shows a pull request whose diff the host refuses, for example because it is too large.
        readPatch(ref).then(
          (read) => ({ ...read, patchMissing: false }),
          (error: LocalChatError) => {
            if (error.code !== "refused") throw error;
            return { patch: "", patchCut: false, omitted: [], omittedReadable: false, patchMissing: true };
          },
        ),
      ]);
      const [events, viewed, methods] = await Promise.all([toEvents(ref, detail, activity), readViewed(ref, detail), mergeMethods(detail)]);
      const open = detail.state === "open";
      const stacks = detail.capabilities.stacks === true && detail.capabilities.stackActions === true && !detail.mergeQueue;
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
          labels: toLabels(detail.labels),
          stack: null,
        },
        body: detail.body,
        reactions: canReactPullRequestDescription(detail) ? toReactions(activity.reactions) : null,
        reviewers: detail.reviewers.map(nameOf),
        can: {
          edit: canEditPullRequestChangeRequest(detail),
          labels: detail.capabilities.labels === true && detail.viewerPermissions.labels !== false,
          reviewers: detail.capabilities.reviewers.request && detail.capabilities.reviewers.listCandidates && detail.viewerPermissions.requestReviewers,
          searchReviewers: detail.capabilities.reviewers.searchCandidates === true,
          // T3 knows the address of this page only on github.com.
          artifacts: detail.capabilities.artifacts === true && detail.url.startsWith("https://github.com/"),
          stack: detail.capabilities.stacks === true,
          mergeStack: stacks && canPerformPullRequestAction(detail, "merge"),
          rebaseStack: detail.capabilities.stackActions === true && detail.viewerPermissions.stackRebase === true,
          autoMergeStack: stacks && detail.capabilities.stackAutoMerge === true && canPerformPullRequestAction(detail, "enable-auto-merge"),
        },
        queue: detail.mergeQueue ? { state: detail.mergeQueue.state, position: detail.mergeQueue.position } : null,
        queueRemoval: open && !detail.mergeQueue && detail.mergeQueueRemoval ? { at: detail.mergeQueueRemoval.removedAt, reason: detail.mergeQueueRemoval.reason } : null,
        head: detail.headSha ?? null,
        checks: toChecks(detail.checks),
        events,
        behindBy: open && detail.baseComparison === "behind" ? (detail.behindBy ?? 1) : 0,
        autoMerge: open && detail.autoMergeEnabled === true,
        mergeMethods: methods,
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
      await act(pull, { action: "merge", mergeMethod: one(method, METHODS), ...at(head) });
    },

    async run(pull, { action, head }) {
      one(action, ACTIONS);
      if (action !== "update-branch" && action !== "enable-auto-merge") return act(pull, { action });
      const detail = await connection.call(WS_METHODS.pullRequestsDetail, toPullRef(pull));
      const [updateMethod] = allowedPullRequestUpdateMethods(detail);
      const [mergeMethod] = await mergeMethods(detail);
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

    async react(pull, { comment, content, on }) {
      await connection.call(WS_METHODS.pullRequestsSetReaction, { ...toPullRef(pull), ...(comment !== undefined ? { subjectId: text(comment) } : {}), content: one(content, REACTIONS), reacted: flag(on) });
    },

    async edit(pull, { title, body }) {
      if (title === undefined && body === undefined) throw invalid("There is nothing to change.");
      if (body !== undefined && typeof body !== "string") throw invalid("The description is a text.");
      await connection.call(WS_METHODS.pullRequestsUpdate, { ...toPullRef(pull), ...(title !== undefined ? { title: text(title).trim() } : {}), ...(body !== undefined ? { body } : {}) });
    },

    async editComment(pull, { id: comment, as }, body) {
      await connection.call(WS_METHODS.pullRequestsUpdateComment, { ...toPullRef(pull), commentId: text(comment), kind: one(as, ["issue-comment", "review-comment"] as const), body: text(body) });
    },

    async labels(pull) {
      const { candidates, truncated } = await connection.call(WS_METHODS.pullRequestsLabelCandidates, toPullRef(pull));
      return { labels: candidates.map(({ name, color, isApplied }) => ({ name, color, applied: isApplied })), more: truncated };
    },

    async setLabel(pull, name, on) {
      await connection.call(WS_METHODS.pullRequestsSetLabels, { ...toPullRef(pull), labels: [text(name)], applied: flag(on) });
    },

    async reviewers(pull, query) {
      const search = typeof query === "string" ? query.trim() : "";
      const { candidates, truncated } = await connection.call(WS_METHODS.pullRequestsReviewerCandidates, { ...toPullRef(pull), ...(search ? { query: search } : {}) });
      return { reviewers: candidates.map(({ id: reviewer, kind, login, isRequested }) => ({ id: reviewer, kind, name: login, requested: isRequested })), more: truncated };
    },

    async requestReviewer(pull, { id: reviewer, kind }, on) {
      await connection.call(WS_METHODS.pullRequestsRequestReviewers, { ...toPullRef(pull), reviewers: [{ id: text(reviewer), kind: one(kind, ["user", "team"]) }], requested: flag(on) });
    },

    async stack(pull) {
      const stack = await connection.call(WS_METHODS.pullRequestsStack, toPullRef(pull));
      return stack && {
        number: stack.number,
        url: stack.url,
        base: stack.base,
        layers: stack.layers.map(({ number, title, isDraft, headBranch, state, headSha }) => ({ number, title: title ?? headBranch, isDraft: isDraft === true, headBranch, state, head: headSha ?? null })),
      };
    },

    async runStack(pull, { action, stack, method }) {
      one(action, ["merge", "enable-auto-merge", "disable-auto-merge", "rebase"]);
      if (action === "disable-auto-merge") return act(pull, { action, stackNumber: stack.number });
      const shown = toT3Stack(stack);
      if (action === "rebase") {
        const layers = shown.layers.filter((layer) => layer.state !== "merged");
        const heads = layers.flatMap(({ number, headSha }) => (headSha ? [{ number, headSha }] : []));
        const top = heads.at(-1);
        if (!top || heads.length !== layers.length || layers.some((layer) => layer.state !== "open")) throw new LocalChatError("refused", "This stack cannot rebase now.");
        return act({ ...pull, number: top.number }, { action: "update-branch", updateMethod: "rebase", stackNumber: stack.number, expectedStackHeads: heads, expectedHeadSha: top.headSha });
      }
      const { heads, blocker } = pullRequestStackMergeScope(shown, pull.number);
      const head = heads.at(-1);
      if (blocker !== null || !head) throw new LocalChatError("refused", "This stack cannot merge now.");
      await act(pull, { action, stackNumber: stack.number, expectedStackHeads: heads, expectedHeadSha: head.headSha, mergeMethod: one(method, METHODS) });
    },

    async artifacts(pull, { page, head, html }) {
      if (!Number.isSafeInteger(page) || page < 1) throw invalid("The page is a positive whole number.");
      const answer = await connection.call(WS_METHODS.pullRequestsArtifacts, {
        ...toPullRef(pull),
        page,
        ...(head ? { headSha: text(head) } : {}),
        ...(html ? { html: { number: html.number, updatedAt: text(html.at) } } : {}),
      });
      return {
        items: answer.items.map(({ number, name, author, markdown, htmlUpdatedAt }) => ({ number, name, author, markdown, htmlAt: htmlUpdatedAt ?? null })),
        more: answer.hasNextPage,
        html: answer.html === undefined ? null : { source: answer.html, preview: pullRequestArtifactDocument(answer.html, true) },
      };
    },

    async filterOptions({ kind, query }) {
      const search = typeof query === "string" ? query.trim().slice(0, LONGEST_QUERY) : "";
      const { labels, authors, truncated } = await connection.call(WS_METHODS.pullRequestsFilterOptions, { kind: one(kind, ["labels", "authors"] as const), ...(search ? { query: search } : {}) });
      return { labels: toLabels(labels), authors: authors.map(({ login }) => login), more: truncated };
    },

    async breakdown(pull) {
      return connection.call(WS_METHODS.pullRequestsChangeBreakdown, toPullRef(pull));
    },

    async chats(pull) {
      const { threads } = await connection.call(WS_METHODS.pullRequestsLinkedThreads, toPullRef(pull));
      return threads.map((thread) => ({ id: thread.id, title: thread.title, archived: thread.archivedAt !== null }));
    },

    async omittedPatch(pull, path) {
      const { patch, patchCut } = await readPatch(toPullRef(pull), { path: openPath(path) });
      return { patch, patchCut };
    },

    async commitPatch(pull, sha) {
      if (!COMMIT_ID.test(sha)) throw invalid("This is not the id of a commit.");
      const { patch, patchCut, omitted } = await readPatch(toPullRef(pull), { commit: sha });
      return { patch, patchCut, omitted };
    },

    async fileContents(pull, { change, oldPath, path }) {
      const { oldContents, newContents } = await connection.call(WS_METHODS.pullRequestsDiffFileContents, {
        ...toPullRef(pull),
        changeType: CHANGES[one(change, Object.keys(CHANGES) as PullChange[])],
        oldPath: openPath(oldPath),
        newPath: openPath(path),
      });
      return { before: oldContents, after: newContents };
    },
  };
}
