/** The issues of the projects, from each tracker that T3 reaches, and the issues that a chat links. */
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { WS_METHODS, id, type RpcInput, type RpcSuccess, type T3ThreadShell } from "./t3.ts";
import { LocalChatError, type IssueDetail, type IssueEvent, type IssueState, type IssueSummary, type IssuesApi, type IssueReaction, type LinkedIssue } from "./types.ts";

type T3Page = RpcSuccess<typeof WS_METHODS.issuesList>;
type T3Issue = Omit<T3Page["entries"][number], "projectId" | "projectTitle">;
type T3Detail = RpcSuccess<typeof WS_METHODS.issuesDetail>;
type T3Ref = RpcInput<typeof WS_METHODS.issuesDetail>;
type T3Place = NonNullable<T3Page["scopes"]>[number];
type T3Link = NonNullable<T3ThreadShell["issues"]>[number];

const PAGE = 50;
/** The most keys that T3 takes in one question. */
const BATCH = 64;
const INVOLVEMENT = { everyone: "all", assigned: "assigned", opened: "authored", mentions: "mentioned" } as const;
/** T3 gives a Git host these English words. A tracker with its own states keeps its own names. */
const COMMON_STATES: ReadonlySet<string> = new Set(["Open", "Closed", "Completed", "Not planned", "Duplicate"]);
const OWN_STATES: ReadonlySet<string> = new Set(["linear", "jira"]);

const pack = (parts: readonly string[]) => parts.map(encodeURIComponent).join("|");
function unpack(value: string, count: number): string[] {
  try {
    const parts = value.split("|").map(decodeURIComponent);
    if (parts.length === count && parts.every(Boolean)) return parts;
  } catch {
    // A broken escape is the same as a wrong id.
  }
  throw new LocalChatError("invalid", "This id does not name an issue or a repository.");
}

const placeId = (place: Omit<T3Place, "host"> & { readonly host?: string | undefined }) => pack([place.projectId, place.tracker, place.host ?? "", place.scope]);
const issueId = (issue: Pick<T3Issue, "tracker" | "host" | "scope" | "key">, projectId: string) => pack([projectId, issue.tracker, issue.host, issue.scope, issue.key]);

function toPlace(value: string) {
  const [projectId, tracker, host, scope] = unpack(value, 4) as [string, string, string, string];
  return { projectId, tracker, host, scope } as unknown as T3Place & { readonly host: string };
}
export function toRef(value: string) {
  const [projectId, tracker, host, scope, key] = unpack(value, 5) as [string, string, string, string, string];
  return { projectId, tracker, host, scope, key } as unknown as T3Ref & { readonly host: string };
}

const toState = (state: T3Issue["state"], tracker: string): IssueState => ({
  id: state.name,
  name: COMMON_STATES.has(state.name) && !OWN_STATES.has(tracker) ? "" : state.name,
  category: state.category,
  reason: state.closeReason === "completed" || state.closeReason === "not-planned" ? state.closeReason : null,
});

/** GitHub gives a color without its "#". */
const toColor = (color: string | null) => (!color ? "transparent" : /^[0-9a-f]{6}$/i.test(color) ? `#${color}` : color);
const toLabel = ({ name, color }: { readonly name: string; readonly color: string | null }) => ({ name, color: toColor(color) });

const toIssue = (issue: T3Issue, projectId: string): IssueSummary => ({
  id: issueId(issue, projectId),
  key: issue.displayKey,
  repository: issue.scope,
  title: issue.title,
  url: issue.url,
  author: issue.author?.login ?? "",
  state: toState(issue.state, issue.tracker),
  createdAt: issue.createdAt,
  updatedAt: issue.updatedAt,
  assignees: issue.assignees.map((person) => person.login),
  labels: issue.labels.map(toLabel),
  comments: issue.commentCount,
});

const toReactions = (reactions: T3Detail["reactions"]): readonly IssueReaction[] | null =>
  reactions?.map(({ content, count, actors, viewerHasReacted }) => ({ content, count, people: actors, mine: viewerHasReacted })) ?? null;

const toComment = (comment: T3Detail["comments"][number]): IssueEvent => ({
  id: comment.id,
  kind: "comment",
  author: comment.author?.login ?? "",
  createdAt: comment.createdAt,
  body: comment.body,
  reactions: toReactions(comment.reactions),
});

const toEvent = (event: T3Detail["events"][number]): IssueEvent => ({
  id: event.id,
  kind: event.kind === "state-changed" ? "moved" : event.kind,
  author: event.actor?.login ?? "",
  createdAt: event.createdAt,
  what: event.detail ?? "",
});

const toLinked = (link: T3Link): LinkedIssue => ({ id: issueId(link, link.projectId), key: link.displayKey, title: link.title, url: link.url });
const same = (link: T3Link, ref: Pick<T3Ref, "tracker" | "scope" | "key"> & { readonly host: string }) =>
  (["tracker", "host", "scope", "key"] as const).every((part) => link[part].trim().toLowerCase() === ref[part].trim().toLowerCase());

export function createIssues({ connection, shell }: Context): IssuesApi {
  const linksOf = (chatId: string) => shell.thread(chatId).issues ?? [];

  /** GitHub refuses a new reason for a closed issue, so a closed one offers only "open". */
  const statesOf = (detail: T3Detail) => {
    // Skynet has no word for "duplicate" yet. An issue that has this state shows as closed.
    const states = detail.states.filter((state) => state.closeReason !== "duplicate" || OWN_STATES.has(detail.tracker)).map((state) => toState(state, detail.tracker));
    const words = states.every((state) => state.name === "");
    return detail.state.category === "closed" && words ? states.filter((state) => state.category === "open") : states;
  };

  const canOf = ({ writable, capabilities, viewerPermissions: viewer }: T3Detail): IssueDetail["can"] =>
    !writable
      ? []
      : [
          ...(capabilities.edit && viewer.edit ? (["edit"] as const) : []),
          ...(capabilities.comment && viewer.comment ? (["comment"] as const) : []),
          ...(viewer.setState ? (["state"] as const) : []),
          ...(capabilities.labels && viewer.labels ? (["labels"] as const) : []),
          ...(capabilities.assignees && viewer.assignees ? (["assignees"] as const) : []),
          ...(capabilities.reactions ? (["react"] as const) : []),
        ];

  return {
    async list({ scope, state, sort, repository, query, cursors, refresh }) {
      const place = repository === undefined ? undefined : toPlace(repository);
      const text = query?.trim();
      const page = await connection.call(WS_METHODS.issuesList, {
        state,
        involvement: INVOLVEMENT[scope],
        sort: sort === "newest" ? "created" : "updated",
        limit: PAGE,
        ...(place ? { projectId: place.projectId, host: place.host } : {}),
        ...(text ? { query: text } : {}),
        ...(cursors ? { cursors } : {}),
        ...(refresh ? { refresh } : {}),
      });
      // T3 narrows to a project. A project can have more than one repository, a fork and its parent.
      const inPlace = (found: string) => !place || found.toLowerCase() === place.scope.toLowerCase();
      const next = Object.entries(page.nextCursors).filter(([key]) => !place || key.toLowerCase().endsWith(` ${place.scope.toLowerCase()}`) || key.toLowerCase().endsWith(`/${place.scope.toLowerCase()}`));
      const failed = page.trackers.filter((tracker) => !tracker.configured);
      const creates = new Set(page.trackers.filter((tracker) => tracker.configured && tracker.capabilities?.create).map((tracker) => tracker.host));
      return {
        issues: page.entries.filter((entry) => inPlace(entry.scope)).map((entry) => toIssue(entry, entry.projectId)),
        places: (page.scopes ?? []).map((found) => ({ id: placeId(found), name: found.scope, host: found.host ?? "", canCreate: creates.has(found.host ?? "") })),
        cursors: next.length > 0 ? Object.fromEntries(next) : null,
        failed: page.errors.length + failed.length,
      };
    },

    async get(issue, refresh) {
      const ref = toRef(issue);
      await shell.ready();
      const [detail, { threads }] = await Promise.all([
        connection.call(WS_METHODS.issuesDetail, { ...ref, ...(refresh ? { refresh } : {}) }),
        connection.call(WS_METHODS.issuesLinkedThreads, { tracker: ref.tracker, host: ref.host, scope: ref.scope, key: ref.key }),
      ]);
      const events = [...detail.comments.map(toComment), ...detail.events.map(toEvent)];
      return {
        issue: { ...toIssue(detail, detail.projectId), id: issue },
        folder: shell.folderPath(detail.projectId),
        body: detail.body,
        can: canOf(detail),
        reactions: toReactions(detail.reactions),
        states: statesOf(detail),
        events: events.sort((a, b) => Date.parse(a.createdAt) - Date.parse(b.createdAt)),
        olderCursor: detail.commentsCursor,
        commentsFailed: detail.commentsUnavailable === true,
        pulls: detail.linkedPullRequests.map(({ url, repository, number, title, state, closesIssue }) => ({ id: url, repository, number, title, state, closes: closesIssue })),
        chats: threads.filter((thread) => thread.archivedAt === null).map(({ id: chat, title }) => ({ id: chat, title })),
      };
    },

    async olderComments(issue, cursor) {
      const { comments, nextCursor } = await connection.call(WS_METHODS.issuesComments, { ...toRef(issue), cursor });
      return { events: comments.map(toComment), olderCursor: nextCursor };
    },

    async choices(issue) {
      const { key: _key, ...place } = toRef(issue);
      const { labels, assignees } = await connection.call(WS_METHODS.issuesCandidates, place);
      return { labels: labels.map(toLabel), people: assignees.map((person) => person.login) };
    },

    async create({ repository, title, body, labels = [], assignees = [] }) {
      const place = toPlace(repository);
      const { key } = await connection.call(WS_METHODS.issuesCreate, { ...place, title, body, labels: [...labels], assignees: [...assignees] });
      return pack([place.projectId, place.tracker, place.host, place.scope, key]);
    },

    async templates(repository) {
      const { templates, externalTemplates = [], blankIssuesEnabled } = await connection.call(WS_METHODS.issuesTemplates, toPlace(repository)).catch((error: unknown) => {
        // T3 has no code for a tracker without templates, for example Jira.
        const { detail } = ((error as LocalChatError).cause ?? {}) as { readonly detail?: string };
        if (detail?.includes("does not support")) return { templates: [], externalTemplates: [], blankIssuesEnabled: true };
        throw error;
      });
      return {
        templates: templates.map(({ key, name, about, title, body, labels, assignees }) => ({ key, name, about: about ?? "", title: title ?? "", body, labels, assignees })),
        links: externalTemplates.map(({ name, about, url }) => ({ name, about: about ?? "", url })),
        blank: blankIssuesEnabled,
      };
    },

    async react(issue, { comment, content, on }) {
      await connection.call(WS_METHODS.issuesReact, { ...toRef(issue), ...(comment ? { subjectId: comment } : {}), content, reacted: on });
    },

    async edit(issue, { title, body }) {
      await connection.call(WS_METHODS.issuesUpdate, { ...toRef(issue), title, body });
    },

    async comment(issue, body) {
      await connection.call(WS_METHODS.issuesComment, { ...toRef(issue), body });
    },

    async setState(issue, state) {
      await connection.call(WS_METHODS.issuesSetState, { ...toRef(issue), state });
    },

    async setLabels(issue, labels) {
      await connection.call(WS_METHODS.issuesUpdate, { ...toRef(issue), labels: labels as string[] });
    },

    async setAssignees(issue, people) {
      const { key, ...place } = toRef(issue);
      // Some trackers name a person by an id that is not the login.
      const { assignees } = people.length > 0 ? await connection.call(WS_METHODS.issuesCandidates, place) : { assignees: [] };
      const ids = people.map((login) => assignees.find((person) => person.login === login)?.id ?? login);
      await connection.call(WS_METHODS.issuesUpdate, { ...place, key, assignees: ids });
    },

    async states(issues) {
      const groups = new Map<string, { readonly ref: ReturnType<typeof toRef>; readonly keys: string[] }>();
      for (const issue of issues) {
        const ref = toRef(issue);
        const group = pack([ref.projectId, ref.tracker, ref.host, ref.scope]);
        if (!groups.has(group)) groups.set(group, { ref, keys: [] });
        groups.get(group)!.keys.push(ref.key);
      }
      const found = await Promise.all(
        [...groups.values()].map(async ({ ref: { key: _key, ...place }, keys }) => {
          try {
            const items = await connection.call(WS_METHODS.issuesSummaries, { ...place, keys: keys.slice(0, BATCH) });
            return items.map((item) => ({ id: pack([place.projectId, place.tracker, place.host, place.scope, item.key]), state: toState(item.state, item.tracker) }));
          } catch {
            return []; // The link stays. Only its state is unknown.
          }
        }),
      );
      return found.flat();
    },

    watchLinks(chatId, onChange, onError) {
      let last = "";
      const emit = () => {
        try {
          const links = linksOf(chatId).map(toLinked);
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

    async link(chatId, issue) {
      await shell.ready();
      shell.thread(chatId);
      const ref = toRef(issue);
      const { url, displayKey, title } = await connection.call(WS_METHODS.issuesDetail, ref);
      const { tracker, host, scope, key, projectId } = ref;
      await connection.command({ type: "thread.issue.link", commandId: newCommandId(), threadId: id(chatId), tracker, host, scope, key, projectId, url, displayKey, title, source: "manual" });
    },

    async unlink(chatId, issue) {
      await shell.ready();
      const ref = toRef(issue);
      const link = linksOf(chatId).find((entry) => same(entry, ref));
      if (!link) throw new LocalChatError("not_found", "This issue is not linked to the chat.");
      const { tracker, host, scope, key } = link;
      await connection.command({ type: "thread.issue.unlink", commandId: newCommandId(), threadId: id(chatId), tracker, host, scope, key });
    },
  };
}
