import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { IssueDetail as TrackerIssue, IssuesApi } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { noteIssue } from "../lib/changes";
import { withReaction } from "@/shared/lib/reactions";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { START_WAIT_MS, engineStarts } from "../lib/engine-errors";
import type { IssueActions, IssueDetail, Load, Reacts } from "../types";

type Choices = Awaited<ReturnType<IssuesApi["choices"]>>;
type Older = Awaited<ReturnType<IssuesApi["olderComments"]>>;
type Events = TrackerIssue["events"];
type Patch = (detail: TrackerIssue) => TrackerIssue;

const same: Patch = (detail) => detail;
const patchIssue =
  (part: Partial<TrackerIssue["issue"]>): Patch =>
  (detail) => ({ ...detail, issue: { ...detail.issue, ...part } });

const reactedIn =
  (comment: string, ...reaction: Parameters<Reacts>) =>
  (events: Events): Events =>
    events.map((event) =>
      event.id === comment && event.kind === "comment" && event.reactions
        ? { ...event, reactions: withReaction(event.reactions, ...reaction) }
        : event,
    );

/** The newest part wins, so a changed comment shows once. */
function joined(
  older: TrackerIssue["events"],
  newest: TrackerIssue["events"],
): TrackerIssue["events"] {
  const [first] = newest;
  if (!first) return newest;
  const fresh = new Set(newest.map(({ id }) => id));
  return [
    ...older.filter(({ id, createdAt }) => !fresh.has(id) && createdAt <= first.createdAt),
    ...newest,
  ];
}

/** One issue and its changes. Give the component a key per issue, so nothing of another issue stays. */
export function useIssue(id: string) {
  const [detail, setDetail] = React.useState<TrackerIssue | null>(null);
  const mayWrite = usePairedMay("POST /local/engine/v1/issues/edit");
  const [choices, setChoices] = React.useState<Choices>({ labels: [], people: [] });
  const [failed, setFailed] = React.useState(false);
  /** What the tracker has, without the changes that still wait. */
  const truth = React.useRef<TrackerIssue | null>(null);
  const turn = React.useRef(0);
  const waiting = React.useRef(0);
  const queue = React.useRef<Promise<unknown>>(Promise.resolve());
  const live = React.useRef(false);
  /** All activity so far, from the first use of "older". A new read gives only the newest part. */
  const [older, setOlder] = React.useState<Older | null>(null);
  const loadsOlder = React.useRef(false);

  const show = React.useCallback((next: TrackerIssue) => {
    setDetail(next);
    noteIssue(next.issue);
  }, []);

  const read = React.useCallback(
    (refresh: boolean): Promise<void> => {
      const now = ++turn.current;
      return ask();
      async function ask(): Promise<void> {
        try {
          const next = await engineCall<TrackerIssue>("issues", "get", id, refresh);
          if (now !== turn.current) return;
          truth.current = next;
          show(next);
        } catch (error) {
          if (now !== turn.current) return;
          if (engineStarts(error))
            setTimeout(() => now === turn.current && void ask(), START_WAIT_MS);
          // A read after a change keeps what shows. Its failure hides nothing.
          else if (truth.current) show(truth.current);
          else setFailed(true);
        }
      }
    },
    [id, show],
  );

  const readChoices = React.useCallback(() => {
    void engineCall<Choices>("issues", "choices", id)
      .then((next) => live.current && setChoices(next))
      // Without choices, the page shows the labels and the people and offers no menu for them.
      .catch(() => {});
  }, [id]);

  React.useEffect(() => {
    live.current = true;
    void read(false);
    return () => {
      live.current = false;
      turn.current++;
    };
  }, [read]);

  const loaded = detail !== null;
  React.useEffect(() => {
    if (loaded) readChoices();
  }, [loaded, readChoices]);

  /** Shows the change at once, sends the changes in their order, then reads the issue again. */
  const change = React.useCallback(
    (patch: Patch, send: () => Promise<unknown>): Promise<boolean> => {
      turn.current++;
      waiting.current++;
      setDetail((last) => last && patch(last));
      const sent = queue.current.then(async () => {
        let done = true;
        try {
          await send();
          if (truth.current) truth.current = patch(truth.current);
        } catch {
          done = false;
          if (live.current) toast.error(msg("issues.action_failed"));
        }
        waiting.current--;
        if (!waiting.current && truth.current) {
          if (live.current) {
            show(truth.current);
            void read(true);
          } else noteIssue(truth.current.issue);
        }
        return done;
      });
      queue.current = sent;
      return sent;
    },
    [read, show],
  );

  const load: Load = failed ? "failed" : detail ? "ready" : "loading";
  const view: IssueDetail | null = detail && {
    ...detail,
    ...(older && { events: joined(older.events, detail.events), olderCursor: older.olderCursor }),
    ...(!mayWrite && { can: [] }),
    allLabels: choices.labels,
    people: choices.people,
  };

  const actions: Omit<IssueActions, "startChat" | "openChat" | "openPull"> = {
    reload: () => {
      setFailed(false);
      void read(true);
    },
    edit: ({ title, body }) =>
      change(
        (last) => ({ ...patchIssue({ title })(last), body }),
        () => engineCall("issues", "edit", id, { title, body }),
      ),
    react: (comment, content, on) => {
      const send = () =>
        engineCall("issues", "react", id, { ...(comment && { comment }), content, on });
      if (!comment) {
        void change(
          (last) => ({
            ...last,
            reactions: last.reactions && withReaction(last.reactions, content, on),
          }),
          send,
        );
        return;
      }
      // An older comment is not in the issue that the engine reads again.
      const showOlder = (now: boolean) =>
        setOlder(
          (last) => last && { ...last, events: reactedIn(comment, content, now)(last.events) },
        );
      showOlder(on);
      void change(
        (last) => ({ ...last, events: reactedIn(comment, content, on)(last.events) }),
        send,
      ).then((done) => !done && live.current && showOlder(!on));
    },
    comment: (body) => change(same, () => engineCall("issues", "comment", id, body)),
    setState: (state) =>
      void change(patchIssue({ state }), () => engineCall("issues", "setState", id, state.id)),
    setLabels: (labels) =>
      void change(patchIssue({ labels }), () =>
        engineCall(
          "issues",
          "setLabels",
          id,
          labels.map(({ name }) => name),
        ),
      ),
    setAssignees: (assignees) =>
      void change(patchIssue({ assignees }), () =>
        engineCall("issues", "setAssignees", id, assignees),
      ),
    linkChat: (chat) =>
      void change(
        (last) => ({ ...last, chats: [...last.chats, chat] }),
        () => engineCall("issues", "link", chat.id, id),
      ),
    unlinkChat: (chat) =>
      void change(
        (last) => ({ ...last, chats: last.chats.filter((one) => one.id !== chat) }),
        () => engineCall("issues", "unlink", chat, id),
      ),
    loadOlder: () => {
      const cursor = view?.olderCursor;
      if (loadsOlder.current || !cursor) return;
      loadsOlder.current = true;
      void engineCall<Older>("issues", "olderComments", id, cursor)
        .then((next) => {
          if (!live.current) return;
          setOlder({ events: [...next.events, ...view.events], olderCursor: next.olderCursor });
        })
        .catch(() => live.current && toast.error(msg("issues.more_failed")))
        .finally(() => (loadsOlder.current = false));
    },
  };

  return { detail: view, load, actions };
}
