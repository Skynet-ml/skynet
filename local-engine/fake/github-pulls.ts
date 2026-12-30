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
  diff: string;
  files: Array<{ path: string; additions: number; deletions: number; viewed: "UNVIEWED" | "VIEWED" | "DISMISSED" }>;
  threads: Array<{ id: string; path: string; line: number; resolved: boolean; comments: string[] }>;
  comments: string[];
}

const at = (minute: number) => `2026-01-01T00:${String(minute).padStart(2, "0")}:00Z`;
const last = { hasNextPage: false, endCursor: null };
const page = (nodes: readonly unknown[]) => ({ totalCount: nodes.length, pageInfo: last, nodes });
const person = (login: string) => ({ __typename: "User", id: `U_${login}`, databaseId: 2, login, name: login, avatarUrl: "https://avatars.githubusercontent.com/u/1" });
const comment = (id: string, author: string, body: string, minute: number) => ({
  id, author: person(author), body, createdAt: at(minute), lastEditedAt: null, url: "https://github.com/acme", isMinimized: false, pullRequestReview: null, reactionGroups: [],
});

const rules = { nodes: [], pageInfo: last };

export function fakePulls() {
  const pulls: FakeReviewPull[] = [];
  /** Each change that arrives, with what it says. */
  const writes: Array<{ name: string; input: Record<string, unknown> }> = [];
  const toNode = (pull: FakeReviewPull) => ({
    __typename: "PullRequest", id: `PR_${pull.number}`, number: pull.number, title: pull.title, url: `https://github.com/acme/${pull.repository}/pull/${pull.number}`, body: "Why this change",
    baseRefName: "main", headRefName: pull.head, headRefOid: pull.oid, state: pull.state, isDraft: pull.isDraft, mergeable: "MERGEABLE", mergeStateStatus: "CLEAN", reviewDecision: "APPROVED",
    additions: pull.files.reduce((sum, file) => sum + file.additions, 0), deletions: pull.files.reduce((sum, file) => sum + file.deletions, 0), changedFiles: pull.files.length,
    createdAt: at(1), updatedAt: at(30), mergedAt: pull.state === "MERGED" ? at(40) : null, mergeCommit: null, mergedBy: null, closedAt: pull.state === "OPEN" ? null : at(40),
    isCrossRepository: false, maintainerCanModify: false, headRepository: { name: pull.repository, nameWithOwner: `acme/${pull.repository}`, viewerPermission: "ADMIN" },
    headRepositoryOwner: { __typename: "Organization", login: "acme" }, headRef: { id: `REF_${pull.number}` }, repository: { nameWithOwner: `acme/${pull.repository}` }, author: person(pull.author),
    autoMergeRequest: null, isMergeQueueEnabled: false, isInMergeQueue: false, mergeQueueEntry: null, viewerCanUpdate: true, viewerDidAuthor: pull.author === "tester", viewerCanUpdateBranch: true, baseRef: { compare: { behindBy: 0 }, rules, refUpdateRule: null }, mergeQueueRemovals: { nodes: [] }, potentialMergeCommit: null,
    reviewRequests: { nodes: [] }, latestReviews: { nodes: [] }, latestOpinionatedReviews: { nodes: [] }, stack: null, labels: { nodes: [] },
    commits: {
      nodes: [{
        commit: {
          id: "C_1", oid: pull.oid, messageHeadline: "First step", committedDate: at(2), parents: { totalCount: 1 }, authors: { nodes: [{ name: pull.author, avatarUrl: person(pull.author).avatarUrl, user: { login: pull.author } }] },
          checkSuites: { totalCount: 0, nodes: [] },
          statusCheckRollup: {
            state: "FAILURE",
            contexts: page([
              { __typename: "StatusContext", id: "S_1", context: "lint", state: "SUCCESS", targetUrl: null, createdAt: at(5), isRequired: false, description: "Lint passed" },
              { __typename: "StatusContext", id: "S_2", context: "tests", state: "FAILURE", targetUrl: "https://example.invalid/tests", createdAt: at(5), isRequired: false, description: "One failed" },
            ]),
          },
        },
      }],
    },
    comments: page(pull.comments.map((body, index) => comment(`IC_${index}`, "dana", body, 10 + index))),
    reviews: page([{ ...comment("RV_1", "dana", "Looks good", 9), state: "APPROVED", submittedAt: at(9), comments: { totalCount: 0 } }]),
    reviewThreads: page(pull.threads.map((thread) => ({
      id: thread.id, isResolved: thread.resolved, isOutdated: false, path: thread.path, line: thread.line, diffSide: "RIGHT",
      comments: page(thread.comments.map((body, index) => comment(`${thread.id}_${index}`, "dana", body, 20 + index))),
    }))),
    reactionGroups: [], reviewDismissals: page([]), timelineItems: page([]),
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
      if (variable("subjectId")) data[`${prefix}node`] = { __typename: "PullRequestReviewThread", id: variable("subjectId"), threadPullRequest: { id: `PR_${String(variable("number"))}` } };
      if (query.includes("search(")) {
        const search = Object.values(variables).filter((value) => typeof value === "string").join(" ");
        const wanted = search.includes("is:merged") ? "MERGED" : /is:closed|state:closed/.test(search) ? "CLOSED" : "OPEN";
        data[`${prefix}search`] = page(pulls.filter((pull) => pull.state === wanted).map(toNode));
      }
      const found = pulls.find((pull) => pull.repository === variable("name") && pull.number === variable("number"));
      const states = ([variable("states")].flat().filter(Boolean) as string[]);
      const all = pulls.filter((pull) => pull.repository === variable("name") && (states.length === 0 || states.includes(pull.state)));
      if (variable("name")) data[`${prefix}repository`] = { ...settings, pullRequest: found ? toNode(found) : null, pullRequests: page(all.map(toNode)) };
    }
    return { data };
  }

  function write(name: string, variables: Record<string, unknown>) {
    const input = { ...variables, ...(variables["input"] as object | undefined) } as Record<string, unknown>;
    writes.push({ name, input });
    const pull = byNode(input["pullRequestId"] ?? input["subjectId"]) ?? pulls[0]!;
    const thread = pull.threads.find((item) => item.id === input["threadId"]);
    if (name.startsWith("MergePullRequest")) pull.state = "MERGED";
    if (name.startsWith("ClosePullRequest")) pull.state = "CLOSED";
    if (name.startsWith("SetFileViewed") || name.startsWith("SetFilesViewed")) {
      for (const file of pull.files) if (JSON.stringify(input).includes(`"${file.path}"`)) file.viewed = "VIEWED";
    }
    if (thread && name === "ResolveReviewThread") thread.resolved = true;
    if (thread && name === "AddReviewThreadReply") thread.comments.push(String(input["body"]));
    if (name.startsWith("Add") && name.includes("Comment")) pull.comments.push(String(input["body"]));
    const answer = { pullRequest: toNode(pull), clientMutationId: null, thread: { id: thread?.id ?? "", isResolved: true }, comment: comment("new", "tester", "", 50), subject: { id: `PR_${pull.number}` }, commentEdge: { node: comment("new", "tester", "", 50) } };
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
    /** A text is a diff. Everything else is JSON. */
    rest(method: string, name: string, rest: string, body: string, accept: string): unknown {
      const pull = pulls.find((item) => item.repository === name && new RegExp(`^/(pulls|issues)/${item.number}(/|$)`).test(rest));
      if (rest.startsWith("/actions/runs")) return { total_count: 0, workflow_runs: [] };
      if (rest.startsWith("/compare/")) return { ahead_by: 1, behind_by: 0, status: "ahead" };
      if (!pull) return undefined;
      if (method !== "GET") {
        const input = JSON.parse(body || "{}") as Record<string, unknown>;
        writes.push({ name: `${method} ${rest}`, input });
        if (rest.endsWith("/comments")) pull.comments.push(String(input["body"]));
        return { id: 1, node_id: "X", html_url: "https://github.com/acme", state: "COMMENTED" };
      }
      if (rest === `/pulls/${pull.number}`) {
        return accept.includes("diff") ? pull.diff : { number: pull.number, base: { sha: "0".repeat(40), ref: "main" }, head: { sha: pull.oid, ref: pull.head } };
      }
      return undefined;
    },
  };
}
