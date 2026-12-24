"use client";

import * as React from "react";

import type { StartStep } from "@/shared/ui/agent/types";

/**
 * Mark the chat on view seen when its turn ends, when the user switches to
 * another chat, and when the chat stops showing. A hidden chat is never marked.
 *
 * The server moves a chat's ``updated_at`` when it saves the reply, after the
 * turn's first meta event marked the chat seen. Without a later mark, a chat
 * the user watched live shows as unread once they leave it.
 *
 * Args:
 *   shownId: The chat on view, or null for a new chat with no id yet.
 *   busy: Whether the chat on view has a turn running or queued.
 *   shown: Whether the chat shows at all (a surface docks it).
 *   markSeen: Marks one chat seen.
 *   keepUnread: Whether the user marked a chat unread, so leaving it keeps it unread.
 */
export function useSeenOnLeave(
  shownId: string | null,
  busy: boolean,
  shown: boolean,
  markSeen: (id: string) => void,
  keepUnread: (id: string) => boolean = () => false,
): void {
  const prev = React.useRef({ id: shownId, busy, shown });
  React.useEffect(() => {
    const was = prev.current;
    prev.current = { id: shownId, busy, shown };
    if (!was.id) return;
    // A chat that does not show was not seen: its reply must stay unread.
    if (!was.shown) return;
    // The user marked it unread while it showed: leaving keeps it unread.
    if (keepUnread(was.id)) return;
    const switched = was.id !== shownId;
    const turnEnded = was.busy && !busy;
    const hidden = !shown;
    if (switched || turnEnded || hidden) markSeen(was.id);
  }, [shownId, busy, shown, markSeen, keepUnread]);
}

/**
 * Read the chat lists again when a chat's turn ends.
 *
 * The server moves ``updated_at`` when it saves the reply, and no event tells
 * the stores. Without a new read, a chat that finished while the user looked at
 * another one keeps its old time and shows no unread dot.
 *
 * Args:
 *   busyIds: The chats with a turn running or queued.
 *   resync: Reads the lists again.
 */
export function useResyncOnTurnEnd(busyIds: ReadonlySet<string>, resync: () => void): void {
  const prev = React.useRef(busyIds);
  React.useEffect(() => {
    const was = prev.current;
    prev.current = busyIds;
    for (const id of was) {
      if (!busyIds.has(id)) {
        resync();
        return;
      }
    }
  }, [busyIds, resync]);
}

/**
 * Read the chat on view again when the server saves a turn that this tab did
 * not run. The server starts such a turn by itself when the chat's background
 * agents end, and only the saved chat holds its reply.
 *
 * A list read can miss a short turn, so a later saved time counts too. The
 * first list read after this tab's own turn only sets the time to compare with.
 *
 * Args:
 *   shownId: The chat on view, or null for a new chat with no id yet.
 *   busy: Whether this tab runs or queues a turn on the chat on view.
 *   serverBusy: The chats with a turn running on the server.
 *   rows: The listed chats.
 *   reload: Reads the chat again and shows it.
 */
export function useReloadOnServerTurn(
  shownId: string | null,
  busy: boolean,
  serverBusy: ReadonlySet<string>,
  rows: ReadonlyArray<{ id: string; updatedAt: string }>,
  reload: (id: string) => void,
): void {
  const prevBusy = React.useRef(serverBusy);
  const seen = React.useRef<{ id: string | null; rows: typeof rows; at: string | null }>({
    id: null,
    rows,
    at: null,
  });
  React.useEffect(() => {
    const wasBusy = prevBusy.current;
    prevBusy.current = serverBusy;
    if (!shownId || busy) {
      seen.current = { id: shownId, rows, at: null };
      return;
    }
    const was = seen.current;
    const switched = was.id !== shownId;
    const row = rows.find((r) => r.id === shownId);
    const fresh = switched || was.rows !== rows;
    const at = fresh ? (row?.updatedAt ?? null) : was.at;
    seen.current = { id: shownId, rows, at };
    const ended = wasBusy.has(shownId) && !serverBusy.has(shownId);
    const saved = !switched && was.at !== null && at !== null && at !== was.at;
    // A running turn saves too; its end brings the read.
    if (ended || (saved && !serverBusy.has(shownId))) reload(shownId);
  }, [shownId, busy, serverBusy, rows, reload]);
}

const START_STEPS_POLL_MS = 3_000;
const START_STEPS_SLOW_POLL_MS = 12_000;

/**
 * Follow the sandbox start of a turn that this tab does not stream: after a
 * reload, or in a second tab. The saved chat holds the steps while they run.
 *
 * The steps begin at the agent's first command, and a failed start can begin
 * again, so the reads go on until every step is finished or the turn ends. They
 * slow down while nothing changes, as a setup can take many minutes.
 *
 * Args:
 *   shownId: The chat on view, or null for a new chat with no id yet.
 *   busy: Whether this tab runs or queues a turn on the chat on view.
 *   serverBusy: The chats with a turn running on the server.
 *   steps: The start steps of the last message on view.
 *   reload: Reads the chat again and shows it. Answers whether that worked.
 */
export function useFollowStartSteps(
  shownId: string | null,
  busy: boolean,
  serverBusy: ReadonlySet<string>,
  steps: readonly StartStep[] | undefined,
  reload: (id: string) => Promise<boolean>,
): void {
  const working = shownId !== null && serverBusy.has(shownId);
  const following = working && !busy;
  // A step that changes starts the quick reads again.
  const progress = steps?.map((step) => step.state).join() ?? "";
  const finished =
    !!steps?.length && steps.every((step) => step.state === "done" || step.state === "skipped");
  const was = React.useRef({ id: shownId, working });
  // The chat whose new turn no read brought yet, so its steps on view are of an earlier turn.
  const unread = React.useRef<string | null>(null);
  const read = React.useCallback(
    async (id: string) => {
      if ((await reload(id)) && unread.current === id) unread.current = null;
    },
    [reload],
  );
  React.useEffect(() => {
    const before = was.current;
    was.current = { id: shownId, working };
    if (before.id !== shownId || !working) unread.current = null;
    // The turn began elsewhere, so this tab does not have its message or its steps.
    if (shownId && following && before.id === shownId && !before.working) {
      unread.current = shownId;
      void read(shownId);
    }
  }, [shownId, following, working, read]);

  React.useEffect(() => {
    if (!shownId || !following) return;
    let timer: number;
    let stopped = false;
    const readIn = (delay: number) => {
      if (stopped || (finished && unread.current === null)) return;
      timer = window.setTimeout(() => {
        if (finished && unread.current === null) return;
        // The next read waits for this one, so slow reads do not pile up.
        void read(shownId).finally(() => readIn(Math.min(delay * 2, START_STEPS_SLOW_POLL_MS)));
      }, delay);
    };
    readIn(START_STEPS_POLL_MS);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [shownId, following, finished, progress, read]);
}
