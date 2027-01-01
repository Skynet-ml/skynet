/** The pull requests of the fake GitHub as the review page reads them: lists, one with its talk, its diff, and the writes. */
export interface FakeReviewPull {
  readonly repository: string;
  readonly number: number;
  title: string;
  author: string;
  head: string;
  oid: string;
  state: "OPEN" | "CLOSED" | "MERGED";
  isDraft: boolean;
  /** Null: the host refuses it as too large, and gives the files one by one. */
  diff: string | null;
  /** The answer for the files one by one. Without it the host has no lines at all. */
  fileList?: ReadonlyArray<object>;
  files: Array<{ path: string; additions: number; deletions: number; viewed: "UNVIEWED" | "VIEWED" | "DISMISSED" }>;
  threads: Array<{ id: string; path: string; line: number; resolved: boolean; comments: string[] }>;
  comments: string[];
  body?: string;
  /** Names of labels, logins of asked reviewers. */
  labels?: string[];
  asked?: string[];
  /** The id of the pull request or of a comment, with the reactions of the tester. */
  reactions?: Record<string, string[]>;
  /** The pull requests of its stack, the first to merge first. */
  stack?: number[];
  artifacts?: Array<{ number: number; name: string; type: "generic" | "embedded_html"; body: string }>;
}

const at = (minute: number) => `2026-01-01T00:${String(minute).padStart(2, "0")}:00Z`;
const last = { hasNextPage: false, endCursor: null };
const page = (nodes: readonly unknown[]) => ({ totalCount: nodes.length, pageInfo: last, nodes });
const person = (login: string) => ({ __typename: "User", id: `U_${login}`, databaseId: 2, login, name: login, avatarUrl: "https://avatars.githubusercontent.com/u/1" });
const comment = (id: string, author: string, body: string, minute: number) => ({
  id, author: person(author), body, createdAt: at(minute), lastEditedAt: null, url: "https://github.com/acme", isMinimized: false, pullRequestReview: null, reactionGroups: [],
});

const LABELS = [{ name: "bug", color: "d73a4a", description: null }, { name: "help", color: "008672", description: null }];
const ROLES = ["dana", "omer", "tester"];

const rules = { nodes: [], pageInfo: last };

const CHECKS = {
  state: "FAILURE",
  contexts: page([
    { __typename: "StatusContext", id: "S_1", context: "lint", state: "SUCCESS", targetUrl: null, createdAt: at(5), isRequired: false, description: "Lint passed" },
    { __typename: "StatusContext", id: "S_2", context: "tests", state: "FAILURE", targetUrl: "https://example.invalid/tests", createdAt: at(5), isRequired: false, description: "One failed" },
  ]),
};

export function fakePulls() {
  const pulls: FakeReviewPull[] = [];
  /** Each change that arrives, with what it says. */
  const writes: Array<{ name: string; input: Record<string, unknown> }> = [];
  const groups = (pull: FakeReviewPull, subject: string) => (pull.reactions?.[subject] ?? []).map((content) => ({ content, viewerHasReacted: true, reactors: { totalCount: 1 }, named: { nodes: [person("tester")] } }));
  const withReactions = (pull: FakeReviewPull, item: ReturnType<typeof comment>) => ({ ...item, reactionGroups: groups(pull, item.id) });
  const toStack = (pull: FakeReviewPull) => ({
    id: 3, number: 3, url: "https://github.com/acme", base: "main",
    pull_requests: pull.stack!.flatMap((number) => pulls.filter((item) => item.number === number && item.repository === pull.repository)).map((item) => ({ title: item.title, draft: item.isDraft, number: item.number, head: { ref: item.head, sha: item.oid }, state: item.state === "OPEN" ? "open" : "closed", merged_at: item.state === "MERGED" ? at(40) : null })),
  });
  /** T3 asks which pull request a comment belongs to before it changes it. */
  const toSubject = (subject: string, id: string) =>
    subject.startsWith("IC_") ? { __typename: "IssueComment", id: subject, pullRequest: { id } }
    : /^T_\d+_/.test(subject) ? { __typename: "PullRequestReviewComment", id: subject, reviewCommentPullRequest: { id } }
    : { __typename: "PullRequestReviewThread", id: subject, threadPullRequest: { id } };
  const toNode = (pull: FakeReviewPull) => ({
    __typename: "PullRequest", id: `PR_${pull.number}`, number: pull.number, title: pull.title, url: `https://github.com/acme/${pull.repository}/pull/${pull.number}`, body: pull.body ?? "Why this change",
    baseRefName: "main", headRefName: pull.head, headRefOid: pull.oid, state: pull.state, isDraft: pull.isDraft, mergeable: "MERGEABLE", mergeStateStatus: "CLEAN", reviewDecision: "APPROVED",
    additions: pull.files.reduce((sum, file) => sum + file.additions, 0), deletions: pull.files.reduce((sum, file) => sum + file.deletions, 0), changedFiles: pull.files.length,
    createdAt: at(1), updatedAt: at(30), mergedAt: pull.state === "MERGED" ? at(40) : null, mergeCommit: null, mergedBy: null, closedAt: pull.state === "OPEN" ? null : at(40),
    isCrossRepository: false, maintainerCanModify: false, headRepository: { name: pull.repository, nameWithOwner: `acme/${pull.repository}`, viewerPermission: "ADMIN" },
    headRepositoryOwner: { __typename: "Organization", login: "acme" }, headRef: { id: `REF_${pull.number}` }, repository: { nameWithOwner: `acme/${pull.repository}` }, author: person(pull.author),
    autoMergeRequest: null, isMergeQueueEnabled: false, isInMergeQueue: false, mergeQueueEntry: null, viewerCanUpdate: true, viewerDidAuthor: pull.author === "tester", viewerCanUpdateBranch: true, baseRef: { compare: { behindBy: 0 }, rules, refUpdateRule: null }, mergeQueueRemovals: { nodes: [] }, potentialMergeCommit: null,
    reviewRequests: { nodes: (pull.asked ?? []).map((login) => ({ requestedReviewer: person(login) })) }, latestReviews: { nodes: [] }, latestOpinionatedReviews: { nodes: [] }, stack: null, stackEntry: null, statusCheckRollup: CHECKS, labels: { nodes: LABELS.filter((label) => pull.labels?.includes(label.name)) },
    commits: {
      nodes: [{
        commit: {
          id: "C_1", oid: pull.oid, messageHeadline: "First step", committedDate: at(2), parents: { totalCount: 1 }, authors: { nodes: [{ name: pull.author, avatarUrl: person(pull.author).avatarUrl, user: { login: pull.author } }] },
          checkSuites: { totalCount: 0, nodes: [] },
          statusCheckRollup: CHECKS,
        },
      }],
    },
    comments: page(pull.comments.map((body, index) => withReactions(pull, comment(`IC_${index}`, index === 0 ? "dana" : "tester", body, 10 + index)))),
    reviews: page([{ ...comment("RV_1", "dana", "Looks good", 9), state: "APPROVED", submittedAt: at(9), comments: { totalCount: 0 } }]),
    reviewThreads: page(pull.threads.map((thread) => ({
      id: thread.id, isResolved: thread.resolved, isOutdated: false, path: thread.path, line: thread.line, diffSide: "RIGHT",
      comments: page(thread.comments.map((body, index) => ({ ...comment(`${thread.id}_${index}`, "dana", body, 20 + index), url: `https://github.com/acme/${pull.repository}/pull/${pull.number}#discussion_r${20 + index}`, pullRequestReview: { url: `https://github.com/acme/${pull.repository}/pull/${pull.number}#pullrequestreview-2` } }))),
    }))),
    reactionGroups: groups(pull, `PR_${pull.number}`), reviewDismissals: page([]), timelineItems: page([]),
    files: page(pull.files.map((file) => ({ path: file.path, additions: file.additions, deletions: file.deletions, viewerViewedState: file.viewed, changeType: "MODIFIED" }))),
  });
  const settings = { mergeCommitAllowed: true, squashMergeAllowed: true, rebaseMergeAllowed: false, autoMergeAllowed: false, viewerPermission: "ADMIN", defaultBranchRef: { name: "main", rules, refUpdateRule: null } };
  const byNode = (value: unknown) => pulls.find((pull) => value === `PR_${pull.number}`);

  /** T3 numbers the variables of each question in a batch: `_0_number`, `_1_number`. */
  function read(variables: Record<string, unknown>, query: string) {
    const prefixes = new Set(Object.keys(variables).map((name) => /^(_\d+_)?/.exec(name)?.[1] ?? ""));
    const data: Record<string, unknown> = { viewer: person("tester"), rateLimit: { cost: 1 } };
    for (const prefix of prefixes) {
      const variable = (name: string) => variables[`${prefix}${name}`];
      if (variable("ids")) data[`${prefix}nodes`] = (variable("ids") as unknown[]).map(() => person("dana"));
      if (variable("subjectId")) data[`${prefix}node`] = toSubject(String(variable("subjectId")), `PR_${String(variable("number"))}`);
      if (query.includes("search(")) {
        const search = Object.values(variables).filter((value) => typeof value === "string").join(" ");
        const wanted = search.includes("is:merged") ? "MERGED" : /is:closed|state:closed/.test(search) ? "CLOSED" : "OPEN";
        data[`${prefix}search`] = page(pulls.filter((pull) => pull.state === wanted).map(toNode));
      }
      const found = pulls.find((pull) => pull.repository === variable("name") && pull.number === variable("number"));
      const states = ([variable("states")].flat().filter(Boolean) as string[]);
      const all = pulls.filter((pull) => pull.repository === variable("name") && (states.length === 0 || states.includes(pull.state)));
      if (variable("name")) data[`${prefix}repository`] = { ...settings, ref: { rules, refUpdateRule: null }, pullRequest: found ? toNode(found) : null, pullRequests: page(all.map(toNode)), labels: page(LABELS), mentionableUsers: page(["dana", "omer"].filter((login) => login.includes(String(variable("query") ?? ""))).map(person)), assignableUsers: page(ROLES.filter((login) => login.includes(String(variable("query") ?? ""))).map(person)) };
    }
    return { data };
  }

  function write(name: string, variables: Record<string, unknown>) {
    const input = { ...variables, ...(variables["input"] as object | undefined) } as Record<string, unknown>;
    writes.push({ name, input });
    const pull = byNode(input["pullRequestId"] ?? input["subjectId"]) ?? pulls[0]!;
    const subject = String(input["subjectId"]);
    const thread = pull.threads.find((item) => item.id === input["threadId"]);
    if (name.startsWith("MergePullRequest")) pull.state = "MERGED";
    if (name === "AddReaction") pull.reactions = { ...pull.reactions, [subject]: [...(pull.reactions?.[subject] ?? []), String(input["content"])] };
    if (name === "RemoveReaction") pull.reactions = { ...pull.reactions, [subject]: (pull.reactions?.[subject] ?? []).filter((content) => content !== input["content"]) };
    if (name === "UpdateIssueComment") pull.comments[Number(String(input["commentId"] ?? input["id"]).slice(3))] = String(input["body"]);
    if (name === "UpdateReviewComment") {
      const [, owner, index] = /^(.*)_(\d+)$/.exec(String(input["commentId"] ?? input["pullRequestReviewCommentId"])) ?? [];
      const talk = pull.threads.find((item) => item.id === owner);
      if (talk) talk.comments[Number(index)] = String(input["body"]);
    }
    if (name.startsWith("ClosePullRequest")) pull.state = "CLOSED";
    if (name.startsWith("SetFileViewed") || name.startsWith("SetFilesViewed")) {
      for (const file of pull.files) if (JSON.stringify(input).includes(`"${file.path}"`)) file.viewed = "VIEWED";
    }
    if (thread && name === "ResolveReviewThread") thread.resolved = true;
    if (thread && name === "AddReviewThreadReply") thread.comments.push(String(input["body"]));
    if (name.startsWith("Add") && name.includes("Comment")) pull.comments.push(String(input["body"]));
    const answer = { pullRequest: toNode(pull), clientMutationId: null, thread: { id: thread?.id ?? "", isResolved: true }, comment: comment("new", "tester", "", 50), subject: { id: `PR_${pull.number}` }, reaction: { content: input["content"] }, issueComment: { id: input["commentId"] }, pullRequestReviewComment: { id: input["commentId"] }, commentEdge: { node: comment("new", "tester", "", 50) } };
    return answer;
  }

  return {
    pulls,
    writes,
    graphql(operation: string, variables: Record<string, unknown>, query: string) {
      if (pulls.length === 0) return undefined;
      if (!query.trimStart().startsWith("mutation")) return read(variables, query);
      const answer = write(operation, variables);
      // The answer has one entry for each field of the mutation.
      const fields = [...query.slice(query.indexOf("{") + 1).matchAll(/(?:^|\s|\{|\})((?:\w+:)?\w+)\(input:/g)].map((match) => match[1]!.split(":")[0]!);
      return { data: Object.fromEntries(fields.map((field) => [field, answer])) };
    },
    /** A text is a diff, and a number is a refusal. Everything else is JSON. */
    rest(method: string, name: string, rest: string, body: string, accept: string, search: URLSearchParams): unknown {
      const stacked = rest.startsWith("/stacks") ? pulls.find((item) => item.repository === name && item.stack && (rest === "/stacks/3" || item.number === Number(search.get("pull_request")))) : undefined;
      if (rest === "/stacks") return stacked ? [toStack(stacked)] : [];
      if (stacked) return toStack(stacked);
      const pull = pulls.find((item) => item.repository === name && new RegExp(`^/(pulls|issues)/${item.number}(/|$)`).test(rest));
      if (rest.startsWith("/actions/runs")) return { total_count: 0, workflow_runs: [] };
      // The one file of the pull requests: its first text at the base, its second at each head.
      if (rest === "/contents/a.txt") return /^0+$/.test(search.get("ref") ?? "") ? "one\n" : "two\n";
      // One commit has its own text, so a test sees which of the two diffs came.
      const made = pulls.find((item) => item.repository === name && rest === `/commits/${item.oid}`);
      if (made)
        return { sha: made.oid, parents: [{ sha: "0".repeat(40) }], files: made.fileList ?? [{ filename: "a.txt", status: "modified", additions: 1, deletions: 1, changes: 2, patch: "@@ -1 +1 @@\n-one\n+step" }] };
      if (rest.startsWith("/compare/")) return { ahead_by: 1, behind_by: 0, status: "ahead" };
      if (!pull) return undefined;
      if (method !== "GET") {
        const input = JSON.parse(body || "{}") as Record<string, unknown>;
        writes.push({ name: `${method} ${rest}`, input });
        const [, label] = /\/labels(?:\/(.+))?$/.exec(rest) ?? [];
        if (rest.endsWith("/labels")) pull.labels = [...(pull.labels ?? []), ...(input["labels"] as string[])];
        else if (label) pull.labels = (pull.labels ?? []).filter((name) => name !== decodeURIComponent(label));
        if (rest.endsWith("/requested_reviewers")) {
          const logins = input["reviewers"] as string[];
          pull.asked = [...(pull.asked ?? []).filter((login) => !logins.includes(login)), ...(method === "POST" ? logins : [])];
        }
        if (method === "PATCH") Object.assign(pull, input);
        if (rest.endsWith("/merge-async")) {
          for (const number of pull.stack!.slice(0, pull.stack!.indexOf(pull.number) + 1)) pulls.find((item) => item.number === number)!.state = "MERGED";
          return { status: "merged", details: {} };
        }
        if (rest.endsWith("/comments")) pull.comments.push(String(input["body"]));
        return { id: 1, node_id: "X", html_url: "https://github.com/acme", state: "COMMENTED" };
      }
      if (rest.endsWith("/artifacts")) return (pull.artifacts ?? []).map((artifact) => ({ ...artifact, commit_oid: pull.oid, updated_at: at(30), updated_by_actor: { login: "dana" } }));
      if (rest === `/pulls/${pull.number}`) {
        if (accept.includes("diff")) return pull.diff ?? 406;
        return { number: pull.number, base: { sha: "0".repeat(40), ref: "main" }, head: { sha: pull.oid, ref: pull.head } };
      }
      if (rest === `/pulls/${pull.number}/files`) return pull.fileList;
      return undefined;
    },
  };
}
