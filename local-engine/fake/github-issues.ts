/** The issues of the fake GitHub: a search, one issue with its comments, and the writes. It has no planning statuses, as most repositories. */
export interface FakeIssue {
  readonly repository: string;
  readonly number: number;
  title: string;
  body: string;
  author: string;
  open: boolean;
  reason: "COMPLETED" | "NOT_PLANNED" | null;
  createdAt: string;
  updatedAt: string;
  assignees: string[];
  labels: string[];
  comments: Array<{ readonly id: string; readonly author: string; readonly body: string; readonly createdAt: string }>;
  /** By content, for the issue (`""`) and for the id of each comment: who reacted. */
  reactions: Record<string, Record<string, string[]>>;
}

const PAGE = 2;
const COLORS: Record<string, string> = { bug: "d73a4a", idea: "a2eeef" };
const PEOPLE = ["tester", "dana"];

const user = (login: string) => ({ __typename: "User", login, avatarUrl: "https://avatars.githubusercontent.com/u/1", name: login });
const labels = (names: readonly string[]) => names.map((name) => ({ name, color: COLORS[name] ?? "ededed" }));
const toRow = (issue: FakeIssue) => ({
  __typename: "Issue", number: issue.number, title: issue.title, url: `https://github.com/acme/${issue.repository}/issues/${issue.number}`,
  state: issue.open ? "OPEN" : "CLOSED", stateReason: issue.reason, createdAt: issue.createdAt, updatedAt: issue.updatedAt, closedAt: issue.open ? null : issue.updatedAt,
  author: user(issue.author), assignees: { nodes: issue.assignees.map(user) }, labels: { nodes: labels(issue.labels) }, comments: { totalCount: issue.comments.length },
});
const last = { hasNextPage: false, endCursor: null };
const groups = (issue: FakeIssue, subject: string) =>
  Object.entries(issue.reactions[subject] ?? {}).map(([content, people]) => ({
    content, viewerHasReacted: people.includes("tester"), reactors: { totalCount: people.length }, named: { nodes: people.map(user) },
  }));
const comments = (issue: FakeIssue, before: string | null) => {
  const end = before === null ? issue.comments.length : Number(before);
  const start = Math.max(0, end - PAGE);
  return {
    totalCount: issue.comments.length,
    pageInfo: { hasPreviousPage: start > 0, startCursor: String(start) },
    nodes: issue.comments.slice(start, end).map((entry) => ({
      ...entry, author: user(entry.author), url: `https://github.com/acme/${issue.repository}/issues/${issue.number}#${entry.id}`, isMinimized: false, reactionGroups: groups(issue, entry.id),
    })),
  };
};
const toDetail = (issue: FakeIssue) => ({
  ...toRow(issue), body: issue.body, viewerCanUpdate: true, viewerCanClose: true, viewerCanReopen: true, reactionGroups: groups(issue, ""),
  assignees: { pageInfo: last, nodes: issue.assignees.map(user) }, labels: { pageInfo: last, nodes: labels(issue.labels) }, comments: comments(issue, null),
  closedByPullRequestsReferences: { pageInfo: last, nodes: [{ number: 7, title: "Fix it", url: `https://github.com/acme/${issue.repository}/pull/7`, state: "OPEN", isDraft: false, repository: { nameWithOwner: `acme/${issue.repository}` } }] },
  timelineItems: { nodes: [] },
});

export function fakeIssues() {
  const issues: FakeIssue[] = [];
  /** Each search that T3 sent, for example `is:issue repo:acme/demo is:open "crash"`. */
  const searches: string[] = [];
  const add = (issue: Partial<FakeIssue> & Pick<FakeIssue, "repository" | "number" | "title">): FakeIssue => {
    const made: FakeIssue = {
      body: "", author: "dana", open: true, reason: null, createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-01T00:00:00Z", assignees: [], labels: [], comments: [], reactions: {}, ...issue,
    };
    issues.push(made);
    return made;
  };
  /** The files of `.github/ISSUE_TEMPLATE` by repository. */
  const templates: Record<string, { readonly files: Readonly<Record<string, string>>; readonly markdown: ReadonlyArray<{ readonly filename: string; readonly name: string; readonly about: string; readonly title: string; readonly body: string; readonly labels: readonly string[]; readonly assignees: readonly string[] }> }> = {};
  const react = (variables: Record<string, unknown>, on: boolean) => {
    const subject = String(variables["subjectId"]);
    const content = String(variables["content"]);
    const issue = issues.find((entry) => subject === `I_${entry.number}` || entry.comments.some((comment) => comment.id === subject))!;
    const kinds = (issue.reactions[subject.startsWith("I_") ? "" : subject] ??= {});
    const others = (kinds[content] ?? []).filter((login) => login !== "tester");
    kinds[content] = on ? [...others, "tester"] : others;
    return { data: { [on ? "addReaction" : "removeReaction"]: { reaction: { content } } } };
  };
  const find = (repository: unknown, number: unknown) => issues.find((issue) => issue.repository === repository && issue.number === Number(number));

  const search = (q: string, cursor: string | null, rows: number) => {
    searches.push(q);
    const words = [...q.matchAll(/"([^"]+)"/g)].map((match) => match[1]!.toLowerCase());
    const found = issues.filter(
      (issue) =>
        q.includes(`repo:acme/${issue.repository} `) &&
        (!q.includes("is:open") || issue.open) && (!q.includes("is:closed") || !issue.open) &&
        (!q.includes("assignee:") || issue.assignees.some((login) => q.includes(`assignee:${login}`))) &&
        words.every((word) => issue.title.toLowerCase().includes(word)),
    );
    const start = Number(cursor ?? 0);
    const end = start + rows;
    return { search: { pageInfo: { hasNextPage: end < found.length, endCursor: String(end) }, nodes: found.slice(start, end).map(toRow) } };
  };

  return {
    issues,
    searches,
    templates,
    add,
    /** The answer to a GraphQL question about issues, or undefined for another question. */
    graphql(operationName: string, variables: Record<string, unknown>): object | undefined {
      if (/^(IssueSearch|IssueDetail|LinkedIssue)WithStatus$|^IssueStatuses$/.test(operationName)) return { errors: [{ message: "Field 'planningStatus' doesn't exist on type 'Issue'" }] };
      const issue = find(variables["name"], variables["number"]);
      const viewer = { login: "tester" };
      switch (operationName) {
        case "IssueViewer":
          return { data: { viewer } };
        case "IssueSearch":
          return { data: search(String(variables["q"]), variables["cursor"] as string | null, Number(variables["rows"])) };
        case "IssueDetail":
          return { data: { viewer, repository: { viewerPermission: "ADMIN", issue: issue ? toDetail(issue) : null } } };
        case "IssueComments":
          return { data: { viewer, repository: { issue: issue ? { comments: comments(issue, String(variables["cursor"])) } : null } } };
        case "IssueCandidates":
          return { data: { repository: { labels: { pageInfo: last, nodes: labels(Object.keys(COLORS)).map((label) => ({ ...label, description: null })) }, assignableUsers: { pageInfo: last, nodes: PEOPLE.map(user) } } } };
        case "IssueNodeId":
          return { data: { repository: { issue: issue ? { id: `I_${issue.number}`, state: issue.open ? "OPEN" : "CLOSED", stateReason: issue.reason } : null } } };
        case "IssueCommentScope": {
          const owner = issues.find((entry) => entry.comments.some((comment) => comment.id === variables["commentId"]));
          return { data: { repository: { issue: issue ? { id: `I_${issue.number}` } : null }, node: owner ? { __typename: "IssueComment", issue: { id: `I_${owner.number}` } } : null } };
        }
        case "AddReaction":
        case "RemoveReaction": {
          const known = issues.some((entry) => variables["subjectId"] === `I_${entry.number}` || entry.comments.some((comment) => comment.id === variables["subjectId"]));
          return known ? react(variables, operationName === "AddReaction") : undefined;
        }
        case "IssueTemplates": {
          const { files = {}, markdown = [] } = templates[String(variables["name"])] ?? {};
          const entries = Object.entries(files).map(([name, text]) => ({ name, object: { __typename: "Blob", text, isTruncated: false } }));
          const nodes = markdown.map((entry) => ({ ...entry, labels: { nodes: entry.labels.map((name) => ({ name })) }, assignees: { nodes: entry.assignees.map((login) => ({ login })) } }));
          return { data: { repository: { templateDirectory: { __typename: "Tree", entries }, issueTemplates: nodes } } };
        }
        case "IssueLinkMetadata":
          return { data: { repository: { issue: issue ? { number: issue.number, title: issue.title, url: toRow(issue).url } : null } } };
        case "LinkedIssue": {
          // T3 numbers the variables of each question in a batch: `_0_number`, `_1_number`.
          const data: Record<string, unknown> = { rateLimit: { cost: 1 } };
          for (const key of Object.keys(variables)) {
            const [, prefix] = /^(_\d+_|)number$/.exec(key) ?? [];
            if (prefix === undefined) continue;
            const found = find(variables[`${prefix}name`], variables[key]);
            data[`${prefix}repository`] = { issue: found ? toRow(found) : null };
          }
          return { data };
        }
        default:
          return undefined;
      }
    },
    /** The answer to a write, or undefined for another request. */
    rest(method: string, repository: string, path: string, text: string): object | undefined {
      const [, number, isComment] = /^\/issues(?:\/(\d+)(\/comments)?)?$/.exec(path) ?? [];
      if (!path.startsWith("/issues") || method === "GET") return undefined;
      const input = (text ? JSON.parse(text) : {}) as { title?: string; body?: string; labels?: string[]; assignees?: string[]; state?: string; state_reason?: string };
      if (!number) {
        const made = add({ repository, number: 1000 + issues.length, title: input.title ?? "", body: input.body ?? "", author: "tester", labels: input.labels ?? [], assignees: input.assignees ?? [] });
        return { number: made.number, html_url: toRow(made).url };
      }
      const issue = find(repository, number);
      if (!issue) return undefined;
      issue.updatedAt = "2026-02-01T00:00:00Z";
      if (isComment) {
        issue.comments.push({ id: `c${issue.comments.length + 1}`, author: "tester", body: input.body ?? "", createdAt: issue.updatedAt });
        return { id: issue.comments.length };
      }
      if (input.title !== undefined) issue.title = input.title;
      if (input.body !== undefined) issue.body = input.body;
      if (input.labels) issue.labels = input.labels;
      if (input.assignees) issue.assignees = input.assignees;
      if (input.state) {
        issue.open = input.state === "open";
        issue.reason = issue.open ? null : input.state_reason === "not_planned" ? "NOT_PLANNED" : "COMPLETED";
      }
      return { number: issue.number, html_url: toRow(issue).url, state: issue.open ? "open" : "closed", labels: issue.labels.map((name) => ({ name })), assignees: issue.assignees.map((login) => ({ login })) };
    },
  };
}
