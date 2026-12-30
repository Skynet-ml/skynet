import type { IssueDetail, IssueState, IssueSummary } from "@/features/issues";
import type samples from "./issues-sample.json";

export type Words = typeof samples.en;

const state = (
  id: string,
  category: IssueState["category"],
  reason: IssueState["reason"] = null,
  name = "",
): IssueState => ({ id, category, reason, name });

const GIT_STATES = [
  state("open", "open"),
  state("completed", "closed", "completed"),
  state("not-planned", "closed", "not-planned"),
];
/** A tracker with its own names for the states. */
const TEAM_STATES = [
  state("todo", "open", null, "Todo"),
  state("review", "open", null, "In Review"),
  state("done", "closed", "completed", "Done"),
  state("canceled", "closed", "not-planned", "Canceled"),
];

const COLORS = ["#d73a4a", "#8a63d2", "#1d76db", "#2da44e"];
export const sampleLabels = (words: Words) =>
  words.labels.map((name, index) => ({ name, color: COLORS[index] ?? "#888888" }));

/** Repository, key, author, assignees, state, labels, comments, age in hours. */
const ROWS: Array<
  [string, string, string, string[], IssueState | undefined, number[], number, number]
> = [
  ["acme/desktop", "#214", "dev-one", ["you"], GIT_STATES[0], [0], 3, 2],
  ["acme/desktop", "#209", "you", [], GIT_STATES[0], [0, 3], 1, 9],
  ["acme/desktop", "#203", "dev-two", ["dev-one"], GIT_STATES[0], [1], 0, 30],
  ["Acme Web", "WEB-31", "dev-two", ["you", "dev-two"], TEAM_STATES[1], [1], 5, 52],
  ["acme/server", "#96", "dev-one", ["dev-two"], GIT_STATES[0], [2], 12, 75],
  ["acme/server", "#91", "you", [], GIT_STATES[0], [], 0, 200],
  ["acme/desktop", "#180", "dev-two", [], GIT_STATES[2], [1], 4, 400],
  ["acme/server", "#77", "dev-one", ["you"], GIT_STATES[1], [2], 2, 700],
];
export const REPOSITORIES = ["acme/desktop", "acme/server", "Acme Web"];

const ago = (now: number, hours: number) => new Date(now - hours * 3_600_000).toISOString();

export function sampleIssues(words: Words, now: number, long: boolean): IssueSummary[] {
  const labels = sampleLabels(words);
  const rows = long ? [0, 1, 2, 3].flatMap(() => ROWS) : ROWS;
  return rows.map(([repository, key, author, assignees, now_, marks, comments, age], index) => ({
    id: `${repository}${key}-${index}`,
    key,
    repository,
    title: `${words.titles[index % ROWS.length] ?? ""}${long ? words.long : ""}`,
    url: "https://example.com",
    author,
    state: now_ ?? state("open", "open"),
    createdAt: ago(now, age * 3 + 5),
    updatedAt: ago(now, age + Math.floor(index / ROWS.length)),
    assignees,
    labels: long ? labels : labels.filter((_, at) => marks.includes(at)),
    comments,
    assignedToMe: assignees.includes("you"),
    openedByMe: author === "you",
    mentionsMe: index % 3 === 0,
  }));
}

export function sampleDetail(words: Words, issue: IssueSummary, now: number): IssueDetail {
  const [first, second] = words.comments;
  const readOnly = issue.key === "#96";
  const bare = issue.key === "#91";
  const mark = issue.labels[0]?.name;
  return {
    body: bare ? "" : words.body,
    can: readOnly ? [] : ["edit", "comment", "state", "labels", "assignees"],
    states: issue.key.startsWith("#") ? GIT_STATES : TEAM_STATES,
    allLabels: sampleLabels(words),
    people: ["you", "dev-one", "dev-two"],
    hasOlder: issue.key === "#214",
    commentsFailed: readOnly,
    events: bare
      ? []
      : [
          {
            id: "a",
            kind: "comment",
            author: "dev-two",
            createdAt: ago(now, 20),
            body: first ?? "",
          },
          ...(mark
            ? [
                {
                  id: "b",
                  kind: "labeled" as const,
                  author: "dev-two",
                  createdAt: ago(now, 19),
                  what: mark,
                },
              ]
            : []),
          {
            id: "c",
            kind: "renamed",
            author: "dev-one",
            createdAt: ago(now, 12),
            what: words.rename,
          },
          { id: "d", kind: "comment", author: "you", createdAt: ago(now, 6), body: second ?? "" },
          { id: "e", kind: "assigned", author: "dev-one", createdAt: ago(now, 5), what: "you" },
          {
            id: "f",
            kind: "referenced",
            author: "dev-one",
            createdAt: ago(now, 2),
            what: "acme/desktop#211",
          },
        ],
    pulls: bare
      ? []
      : [
          {
            id: "p1",
            repository: "acme/desktop",
            number: 211,
            title: words.pull,
            state: "open",
            closes: true,
          },
          {
            id: "p2",
            repository: "acme/desktop",
            number: 198,
            title: words.pull2,
            state: "merged",
            closes: false,
          },
        ],
    chats: bare ? [] : [{ id: "chat-0", title: words.chats[0] ?? "" }],
  };
}
