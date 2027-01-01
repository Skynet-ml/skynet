import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type {
  PullAddress,
  PullBreakdown,
  PullChecks,
  PullReview,
  PullReviewsApi,
  PullStack,
} from "@/features/local-engine/types";
import { withReaction, type ReactionContent } from "@/shared/lib/reactions";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { START_WAIT_MS, engineStarts } from "../lib/engine-errors";
import { onPullChange, tellPullChange } from "../lib/changes";
import { newCommits, pullDetail, pullFiles, readOnlyPull, reviewComments, type ListedPull } from "../lib/map";
import { taskPrompt } from "../lib/prompts";
import { startPullChat } from "../lib/start-chat";
import { text } from "../text";
import type { Load, MergeMethod, PullActions, PullFile } from "../types";

/** `shown` holds the lines on screen. They change only when the user asks for the new commits. */
interface Reviews {
  shown: PullReview;
  newest: PullReview;
}
/** The project keeps no choice of its own when it is the same as the general one. */
async function keepMethod(address: PullAddress | null, method: MergeMethod): Promise<void> {
  if (!address) return;
  const { project } = address;
  try {
    const { general } = await engineCall<{ general: MergeMethod | null }>("sourceControl", "mergeMethod");
    await engineCall("sourceControl", "setMergeMethod", {
      project,
      method: method === general ? null : method,
    });
  } catch {
    toast.error(text("action_failed"));
  }
}
type Patch = (review: PullReview) => PullReview;

const viewedAs =
  (path: string, value: "yes" | "changed" | undefined): Patch =>
  (review) => {
    const { [path]: _old, ...viewed } = review.viewed;
    return { ...review, viewed: value ? { ...viewed, [path]: value } : viewed };
  };
const resolvedAs =
  (thread: string, resolved: boolean): Patch =>
  (review) => ({
    ...review,
    events: review.events.map((event) =>
      event.kind === "thread" && event.id === thread ? { ...event, resolved } : event,
    ),
  });

const reactedAs =
  (comment: string | null, content: ReactionContent, on: boolean): Patch =>
  (review) => {
    const next = <Of extends Pick<PullReview, "reactions">>(one: Of): Of =>
      one.reactions ? { ...one, reactions: withReaction(one.reactions, content, on) } : one;
    if (comment === null) return next(review);
    return {
      ...review,
      events: review.events.map((event) => {
        if (event.kind === "commit") return event;
        if (event.kind !== "thread") return event.id === comment ? next(event) : event;
        return {
          ...event,
          comments: event.comments.map((one) => (one.id === comment ? next(one) : one)),
        };
      }),
    };
  };
const labelledAs =
  (name: string, color: string | null, on: boolean): Patch =>
  (review) => {
    const others = review.pull.labels.filter((label) => label.name !== name);
    return {
      ...review,
      pull: { ...review.pull, labels: on ? [...others, { name, color }] : others },
    };
  };
const reviewedBy =
  (name: string, on: boolean): Patch =>
  (review) => {
    const others = review.reviewers.filter((reviewer) => reviewer !== name);
    return { ...review, reviewers: on ? [...others, name] : others };
  };

/** T3's own waits: a check that still runs is asked for sooner. */
const checksWait = (checks: PullReview["checks"]) =>
  !checks.length || checks.some(({ status }) => status === "pending" || status === "action-required")
    ? 45_000
    : 60_000;

type Answer<Method extends "labels" | "reviewers" | "artifacts" | "chats" | "fileContents"> = Awaited<
  ReturnType<PullReviewsApi[Method]>
>;

/** The new answer. When it has no patch, the lines on screen stay for the same commit. */
const withLines = (next: PullReview, last?: PullReview): PullReview => {
  if (!last || !next.patchMissing || last.patchMissing || last.head !== next.head) return next;
  const { patch, patchCut, omitted, omittedReadable } = last;
  return { ...next, patch, patchCut, omitted, omittedReadable, patchMissing: false };
};

/**
 * One pull request and its changes. Give the component a key per address, so nothing of another one stays.
 * While `open` is false nobody sees it, so its checks are not read.
 */
export function usePull(url: string, row?: ListedPull, chatId?: string, open = true) {
  const [reviews, setReviews] = React.useState<Reviews | null>(null);
  const mayWrite = usePairedMay("POST /local/engine/v1/pullReviews/merge");
  const [stack, setStack] = React.useState<PullStack | null | undefined>();
  const [failed, setFailed] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const address = React.useRef<PullAddress | null>(null);
  const turn = React.useRef(0);
  const waiting = React.useRef(0);
  const queue = React.useRef<Promise<unknown>>(Promise.resolve());
  const live = React.useRef(false);
  const [self] = React.useState(() => ({}));
  const listedRow = React.useRef(row);

  const read = React.useCallback(
    (fresh: boolean): Promise<void> => {
      const now = ++turn.current;
      const ask = async (): Promise<void> => {
        try {
          if (!address.current) {
            const known = listedRow.current;
            const { project, host, repository, number } =
              known ??
              (await engineCall<PullAddress>("pullReviews", "locate", url, ...(chatId ? [chatId] : [])));
            address.current = { project, host, repository, number };
          }
          const next = await engineCall<PullReview>("pullReviews", "get", address.current, fresh);
          if (now !== turn.current) return;
          setFailed(false);
          setReviews((last) => {
            const newest = withLines(next, last?.newest);
            const stays = last && last.shown.head !== next.head && !last.shown.patchMissing;
            return { shown: stays ? last.shown : newest, newest };
          });
          if (!next.can.stack) return setStack(null);
          try {
            const found = await engineCall<PullStack | null>("pullReviews", "stack", address.current);
            if (now === turn.current) setStack(found);
          } catch {
            // The pull request still shows. Only its merge waits for the next answer.
          }
        } catch (error) {
          if (now !== turn.current) return;
          if (engineStarts(error)) setTimeout(() => now === turn.current && void ask(), START_WAIT_MS);
          else setFailed(true);
        }
      };
      return ask();
    },
    [url, chatId],
  );

  React.useEffect(() => {
    live.current = true;
    void read(false);
    // A fresh read makes the engine tell of a change again, so this one takes the engine's memory.
    const stop = onPullChange(
      () => {
        if (!waiting.current) void read(false);
      },
      self,
      () => address.current,
    );
    return () => {
      live.current = false;
      turn.current++;
      stop();
    };
  }, [read, self]);

  /** Sends the changes in their order, then reads the pull request again. False when the host refused. */
  const change = React.useCallback(
    (method: string, args: unknown[], patch?: Patch, undo?: Patch): Promise<boolean> => {
      const both = (apply: Patch) =>
        setReviews((last) => last && { shown: apply(last.shown), newest: apply(last.newest) });
      turn.current++;
      waiting.current++;
      if (patch) both(patch);
      const sent = queue.current.then(async () => {
        const pull = address.current as PullAddress;
        let done = true;
        try {
          await engineCall("pullReviews", method, pull, ...args);
        } catch {
          done = false;
          if (live.current) {
            if (undo) both(undo);
            toast.error(text("action_failed"));
          }
        }
        waiting.current--;
        if (!waiting.current && live.current) await read(true);
        if (done) tellPullChange(pull, self);
        return done;
      });
      queue.current = sent;
      return sent;
    },
    [read, self],
  );

  /** A change of the pull request itself. No second one starts before the host answered. */
  const hostAction = (method: string, input: object) => {
    if (busy) return;
    setBusy(true);
    void change(method, [input]).finally(
      () => live.current && setBusy(false),
    );
  };

  const shown = reviews?.shown;
  const newest = reviews?.newest;

  const [alone, setAlone] = React.useState(true);
  const wait = alone && newest?.pull.state === "open" ? checksWait(newest.checks) : null;
  const missed = React.useRef(false);
  React.useEffect(() => {
    if (wait === null) return;
    if (!open) {
      missed.current = true;
      return;
    }
    const ask = () => {
      if (document.hidden || waiting.current) return;
      const now = turn.current;
      void engineCall<PullChecks | null>("pullReviews", "checks", address.current).then(
        (next) => {
          // A read or a change that came after the question has newer facts.
          if (now !== turn.current) return;
          if (!next) return setAlone(false);
          if (next.state !== "open") return void read(true);
          const patch: Patch = (review) => ({
            ...review,
            checks: next.checks,
            pull: { ...review.pull, checks: next.result },
          });
          setReviews((last) => last && { shown: patch(last.shown), newest: patch(last.newest) });
        },
        () => {
          // The last checks stay. The next turn asks again.
        },
      );
    };
    if (missed.current) ask();
    missed.current = false;
    const timer = setInterval(ask, wait);
    return () => clearInterval(timer);
  }, [wait, open, read]);

  const patch = shown?.patch;
  const sent = React.useMemo(
    () => (shown ? pullFiles(shown) : []),
    // The marks of the user change `shown`, and the lines stay.
    [patch, shown?.patchCut, shown?.omitted],
  );
  // The lines that the user asked for, of the commit on screen only.
  const [loaded, setLoaded] = React.useState<{
    head: string | null;
    files: ReadonlyArray<Omit<PullFile, "viewed">>;
  } | null>(null);
  const files = React.useMemo(() => {
    if (!loaded || loaded.head !== (shown?.head ?? null)) return sent;
    return sent.map((file) => loaded.files.find(({ path }) => path === file.path) ?? file);
  }, [sent, loaded, shown?.head]);
  const whole = shown && newest ? pullDetail(newest, files, newCommits(shown, newest), busy, stack, shown.patchMissing) : null;
  const detail = whole && !mayWrite ? readOnlyPull(whole) : whole;
  const load: Load = detail ? "ready" : failed ? "failed" : "loading";

  const shownHead = shown?.head ?? null;
  const ask = <Of>(method: string, ...args: unknown[]) =>
    engineCall<Of>("pullReviews", method, address.current as PullAddress, ...args);
  const actions: PullActions = {
    reload: () => {
      setFailed(false);
      return read(true);
    },
    openInChat: (_id, task) => {
      if (newest) void startPullChat(newest.pull, taskPrompt(newest, task));
    },
    merge: (_id, method) => hostAction("merge", { method, head: shownHead }),
    run: (_id, action) => hostAction("run", { action, head: shownHead }),
    comment: (_id, body) => change("comment", [body]),
    reply: (_id, thread, body) => change("reply", [thread, body]),
    resolve: (_id, thread, resolved) =>
      void change(
        "setResolved",
        [thread, resolved],
        resolvedAs(thread, resolved),
        resolvedAs(thread, !resolved),
      ),
    setViewed: (_id, path, viewed) =>
      void change(
        "setViewed",
        [path, viewed],
        viewedAs(path, viewed ? "yes" : undefined),
        viewedAs(path, newest?.viewed[path]),
      ),
    submitReview: (_id, { verdict, body, comments }) => {
      const { comments: lines, rest } = reviewComments(files, comments);
      return change("submitReview", [
        {
          verdict,
          body: [body, rest].filter(Boolean).join("\n\n"),
          head: shownHead,
          comments: lines,
        },
      ]);
    },
    loadNewCommits: () => setReviews((last) => last && { ...last, shown: last.newest }),
    react: (comment, content, on) =>
      void change(
        "react",
        [{ ...(comment !== null && { comment }), content, on }],
        reactedAs(comment, content, on),
        reactedAs(comment, content, !on),
      ),
    edit: ({ title, body }) =>
      title === newest?.pull.title && body === newest?.body
        ? Promise.resolve(true)
        : change("edit", [
            {
              ...(title !== newest?.pull.title && { title }),
              ...(body !== newest?.body && { body }),
            },
          ]),
    editComment: ({ id, editAs }, body) => change("editComment", [{ id, as: editAs }, body]),
    labels: async () => {
      const { labels, more } = await ask<Answer<"labels">>("labels");
      return { items: labels.map(({ applied, ...one }) => ({ ...one, id: one.name, on: applied })), more };
    },
    setLabel: ({ name, color = null }, on) =>
      void change("setLabel", [name, on], labelledAs(name, color, on), labelledAs(name, color, !on)),
    reviewers: async (query) => {
      const { reviewers, more } = await ask<Answer<"reviewers">>("reviewers", ...(query ? [query] : []));
      return { items: reviewers.map(({ requested, ...one }) => ({ ...one, on: requested })), more };
    },
    requestReviewer: ({ id, kind, name }, on) =>
      void change("requestReviewer", [{ id, kind }, on], reviewedBy(name, on), reviewedBy(name, !on)),
    runStack: (action, method) => {
      if (!stack) return;
      const { number, layers } = stack;
      hostAction("runStack", { action, stack: { number, layers }, ...(method && { method }) });
    },
    keepMethod: (method) => void keepMethod(address.current, method),
    loadLines: async (path) => {
      const { patch: lines, patchCut } = await ask<{ patch: string; patchCut: boolean }>(
        "omittedPatch",
        path,
      );
      const file = pullFiles({ patch: lines, patchCut, omitted: [], omittedReadable: false }).find(
        (one) => one.path === path && one.hunks,
      );
      if (!file || !live.current) return false;
      setLoaded((last) => ({
        head: shownHead,
        files: [...(last?.head === shownHead ? last.files : []), file],
      }));
      return true;
    },
    commitFiles: async (sha) => {
      const sent = await ask<Pick<PullReview, "patch" | "patchCut" | "omitted">>("commitPatch", sha);
      return pullFiles({ ...sent, omittedReadable: false }).map(
        // The complete texts are those of the pull request, not of this commit.
        ({ unfolds: _, ...file }) => ({ ...file, viewed: "no" }),
      );
    },
    fullTexts: ({ path, oldPath = path, unfolds = "edited" }) =>
      ask<Answer<"fileContents">>("fileContents", { change: unfolds, oldPath, path }),
    breakdown: () => ask<PullBreakdown | null>("breakdown"),
    chats: () => ask<Answer<"chats">>("chats"),
    artifacts: (page, html) =>
      ask<Answer<"artifacts">>("artifacts", { page, head: newest?.head ?? null, ...(html && { html }) }),
  };

  return {
    // The host tells only the list whose review it waits for.
    pull: newest
      ? { ...newest.pull, id: url, reviewRequested: row?.reviewRequested ?? false }
      : (row ?? null),
    head: newest?.head ?? null,
    detail,
    load,
    actions,
  };
}
