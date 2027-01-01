"use client";

import * as React from "react";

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
 * A list read can miss a short turn, so a saved time later than the one of the
 * messages on view counts too. One saved time brings one read, also when that
 * read fails. Both times come from the server, so the browser's clock is not used.
 *
 * A turn that the server refused for a scheduled run brings one read too, as
 * the next send needs that run on view.
 *
 * Args:
 *   shownId: The chat on view, or null for a new chat with no id yet.
 *   busy: Whether this tab runs or queues a turn on the chat on view.
 *   serverBusy: The chats with a turn running on the server.
 *   rows: The listed chats.
 *   savedAt: The saved time of the messages on view, or null when it is not known.
 *   reload: Reads the chat again and shows it.
 *   refused: Whether the server refused this tab's latest turn for a scheduled run.
 */
export function useReloadOnServerTurn(
  shownId: string | null,
  busy: boolean,
  serverBusy: ReadonlySet<string>,
  rows: ReadonlyArray<{ id: string; updatedAt: string }>,
  savedAt: string | null,
  reload: (id: string) => void,
  refused = false,
): void {
  const prevBusy = React.useRef(serverBusy);
  const asked = React.useRef<{ id: string | null; at: string | null; refused: boolean }>({
    id: null,
    at: null,
    refused: false,
  });
  React.useEffect(() => {
    const wasBusy = prevBusy.current;
    prevBusy.current = serverBusy;
    if (asked.current.id !== shownId) asked.current = { id: shownId, at: null, refused: false };
    const wasRefused = asked.current.refused;
    asked.current.refused = refused;
    if (!shownId || busy) return;
    const at = rows.find((r) => r.id === shownId)?.updatedAt ?? null;
    const ended = wasBusy.has(shownId) && !serverBusy.has(shownId);
    const newer =
      at !== null && savedAt !== null && at !== asked.current.at && Date.parse(at) > Date.parse(savedAt);
    // A running turn saves too; its end brings the read.
    if (!ended && (!refused || wasRefused) && (!newer || serverBusy.has(shownId))) return;
    asked.current.at = at;
    reload(shownId);
  }, [shownId, busy, serverBusy, rows, savedAt, reload, refused]);
}

/**
 * Let only one read of a chat run at a time.
 *
 * A read that is asked for during another one waits for it, as the running one
 * can miss the newest change. All that ask in that time share one later read.
 *
 * Args:
 *   reload: Reads a chat again and shows it. Answers whether that worked.
 */
export function useOneReadAtATime(
  reload: (id: string) => Promise<boolean>,
): (id: string) => Promise<boolean> {
  const running = React.useRef(
    new Map<string, { now: Promise<boolean>; next: Promise<boolean> | null }>(),
  );
  return React.useCallback(
    (id: string) => {
      const start = (): Promise<boolean> => {
        const entry = { now: reload(id).catch(() => false), next: null };
        running.current.set(id, entry);
        void entry.now.then(() => {
          if (!entry.next) running.current.delete(id);
        });
        return entry.now;
      };
      const open = running.current.get(id);
      if (!open) return start();
      open.next ??= open.now.then(start);
      return open.next;
    },
    [reload],
  );
}

/**
 * Follow the sandbox start of a turn that this tab does not stream: after a
 * reload, or in a second tab. The saved chat holds the steps while they run.
 *
 * The chat's row in the list says when a step changed, so the chat is read at
 * the start of a turn and at each new mark, and never on a timer. A hidden tab
 * reads no list, so it reads no chat. A read that failed is tried again after
 * the next list read.
 *
 * Args:
 *   shownId: The chat on view, or null for a new chat with no id yet.
 *   busy: Whether this tab runs or queues a turn on the chat on view.
 *   rows: The listed chats, new after each list read.
 *   reload: Reads the chat again and shows it. Answers whether that worked.
 */
export function useFollowStartSteps(
  shownId: string | null,
  busy: boolean,
  rows: ReadonlyArray<{ id: string; activity?: string; startMark?: string | null }>,
  reload: (id: string) => Promise<boolean>,
): void {
  const row = rows.find((r) => r.id === shownId);
  const working = row?.activity === "working" || row?.activity === "waiting";
  const mark = row?.startMark ?? "";
  const was = React.useRef({ id: shownId, working });
  // For each chat with a running turn, the mark that its shown messages have (null before the
  // turn's first read) and the mark that a read is under way for.
  const turns = React.useRef(new Map<string, { read: string | null; asked: string | null }>());
  React.useEffect(() => {
    const before = was.current;
    was.current = { id: shownId, working };
    if (!shownId) return;
    if (!working) {
      turns.current.delete(shownId);
      return;
    }
    // The turn began elsewhere, so this tab does not have its message.
    const began = before.id === shownId && !before.working;
    let turn = turns.current.get(shownId);
    if (!turn) {
      turn = { read: began ? null : "", asked: null };
      turns.current.set(shownId, turn);
    }
    // The stream of this tab brings the steps itself.
    if (busy) turn.read = mark;
    if (turn.read === mark || turn.asked === mark) return;
    const asking = turn;
    asking.asked = mark;
    void reload(shownId).then((shown) => {
      if (shown) asking.read = mark;
      if (asking.asked === mark) asking.asked = null;
    });
  }, [shownId, busy, working, mark, rows, reload]);
}
