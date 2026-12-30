import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { PullAddress, PullReview } from "@/features/local-engine/types";
import { START_WAIT_MS, engineStarts } from "../lib/engine-errors";
import { onPullChange, tellPullChange } from "../lib/changes";
import { newCommits, pullDetail, pullFiles, reviewComments, type ListedPull } from "../lib/map";
import { taskPrompt } from "../lib/prompts";
import { startPullChat } from "../lib/start-chat";
import { text } from "../text";
import type { Load, PullActions } from "../types";

/** `shown` holds the lines on screen. They change only when the user asks for the new commits. */
interface Reviews {
  shown: PullReview;
  newest: PullReview;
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

/** One pull request and its changes. Give the component a key per address, so nothing of another one stays. */
export function usePull(url: string, row?: ListedPull, chatId?: string) {
  const [reviews, setReviews] = React.useState<Reviews | null>(null);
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
          setReviews((last) => ({
            shown: last && last.shown.head !== next.head ? last.shown : next,
            newest: next,
          }));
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
    void change(method, [{ ...input, head: reviews?.shown.head ?? null }]).finally(
      () => live.current && setBusy(false),
    );
  };

  const shown = reviews?.shown;
  const newest = reviews?.newest;
  const patch = shown?.patch;
  const files = React.useMemo(
    () => (shown ? pullFiles(shown) : []),
    // The marks of the user change `shown`, and the lines stay.
    [patch, shown?.patchCut, shown?.omitted],
  );
  const detail = shown && newest ? pullDetail(newest, files, newCommits(shown, newest), busy) : null;
  const load: Load = detail ? "ready" : failed ? "failed" : "loading";

  const actions: PullActions = {
    reload: () => {
      setFailed(false);
      void read(true);
    },
    openInChat: (_id, task) => {
      if (newest) void startPullChat(newest.pull, taskPrompt(newest, task));
    },
    merge: (_id, method) => hostAction("merge", { method }),
    run: (_id, action) => hostAction("run", { action }),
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
          head: shown?.head ?? null,
          comments: lines,
        },
      ]);
    },
    loadNewCommits: () => setReviews((last) => last && { ...last, shown: last.newest }),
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
