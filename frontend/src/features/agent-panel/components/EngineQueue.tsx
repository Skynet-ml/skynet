"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { knownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import { ownText, withoutContext } from "@/features/local-engine/turns";
import { commandOf } from "@/shared/lib/key-rules";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { PairedFields } from "@/shared/ui/paired-may";
import { formatMsg, msg } from "@/shared/lib/messages";
import { reachesControl } from "@/shared/ui/agent/composer-keys";
import { MediaUrlContext } from "@/shared/ui/agent/media-attachments";
import { PendingMessages } from "@/shared/ui/agent/pending-messages";
import { Button } from "@/shared/ui/primitives/button";
import { Textarea } from "@/shared/ui/primitives/textarea";

import { resolveChatMediaUrl } from "../lib/chat-media";
import { engineFile } from "../lib/engine-media";
import { onEngineQueued } from "../lib/engine-turns";
import { queueMove } from "../lib/queue-move";

interface Waiting {
  turnId: string;
  text: string;
  held: boolean;
  files?: ReadonlyArray<{ id: string; name: string; mimeType: string }>;
}

interface OpenEdit {
  turnId: string;
  text: string;
  from: string;
}

/** The open edit of each chat, so that it is there again when the user comes back to the chat. */
const openEdits = new Map<string, OpenEdit>();

const READ_MS = 2_000;
/** A longer queue shows its first messages and a button for the rest. */
const VISIBLE_ROWS = 3;

/**
 * Above the message box: the messages that wait in the queue of the engine, so every window shows them.
 * A follow-up that the engine did not take yet shows in the box's own tray.
 */
export function EngineQueue({
  chatId,
  onKeepEdit,
  className,
}: {
  chatId: string;
  /** Gets the changed text of an edit whose message left the queue before the user saved it. */
  onKeepEdit: (text: string) => void;
  className?: string;
}) {
  const status = React.useSyncExternalStore(
    onEngineChats,
    () => knownEngineChat(chatId)?.status,
    () => undefined,
  );
  const working = ["starting", "running", "waiting"].includes(status ?? "");
  // Null until the first read: until then, no message left the queue.
  const [list, setQueued] = React.useState<readonly Waiting[] | null>(null);
  const queued = list ?? [];
  const [edit, showEdit] = React.useState(() => openEdits.get(chatId) ?? null);
  const setEdit = (next: OpenEdit | null) => {
    if (next) openEdits.set(chatId, next);
    else openEdits.delete(chatId);
    showEdit(next);
  };
  const [showAll, setShowAll] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const changing = React.useRef(false);
  const root = React.useRef<HTMLDivElement | null>(null);
  const waits = queued.length > 0;
  // A read that started before a change shows the queue of that time, so its answer is dropped.
  const age = React.useRef(0);
  // Skynet's notes for the agent behind each message. An edit keeps them.
  const contexts = React.useRef<ReadonlyMap<string, string>>(new Map());

  const read = React.useCallback(async () => {
    const mine = ++age.current;
    try {
      const chat = await engineCall<{ queued: readonly Waiting[] }>("threads", "get", chatId);
      if (mine !== age.current) return;
      contexts.current = new Map(chat.queued.map(({ turnId, text }) => [turnId, text.slice(withoutContext(text).length)]));
      setQueued(chat.queued.map((one) => ({ ...one, text: ownText(one.text) })));
    } catch {
      // The next read asks again.
    }
  }, [chatId]);

  React.useEffect(() => onEngineQueued(() => void read()), [read]);

  React.useEffect(() => {
    if (status === undefined) return;
    let ended = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const loop = async () => {
      await read();
      if (!ended && (working || waits)) timer = setTimeout(() => void loop(), READ_MS);
    };
    void loop();
    return () => {
      ended = true;
      clearTimeout(timer);
      age.current += 1;
    };
  }, [status, working, waits, read]);

  // One permission covers each change of the queue.
  const may = usePairedMay("POST /local/engine/v1/turns/editQueued");
  const change = async (method: string, ...args: unknown[]) => {
    if (changing.current) return;
    changing.current = true;
    setBusy(true);
    try {
      await engineCall("turns", method, chatId, ...args);
      // Before the next read: a message that the user removed or saved leaves no edit to keep.
      const now = openEdits.get(chatId);
      if (now?.turnId === args[0] && (method === "cancelQueued" || (method === "editQueued" && now?.text.trim() === ownText(String(args[1])))))
        setEdit(null);
    } catch {
      toast.error(msg("agent.engine_queue.failed"));
    } finally {
      await read();
      changing.current = false;
      setBusy(false);
    }
  };

  const editing = edit && queued.some(({ turnId }) => turnId === edit.turnId) ? edit : null;
  const closeLost = React.useEffectEvent((gone: OpenEdit) => {
    const { text, from } = gone;
    // A change that ended after the user left the chat already closed it.
    const open = openEdits.get(chatId) === gone;
    setEdit(null);
    if (!open || !text.trim() || text.trim() === from.trim()) return;
    onKeepEdit(text);
    toast.info(msg("agent.engine_queue.edit_kept"));
  });
  // While a change is open, its answer tells why the message left.
  const lost = list && !busy && !editing ? edit : null;
  React.useEffect(() => {
    if (lost) closeLost(lost);
  }, [lost]);
  const sendNow = (turnId: string) =>
    void change(working ? "promoteQueued" : "resumeQueue", turnId);
  const startEdit = ({ turnId, text }: Waiting) => setEdit({ turnId, text, from: text });

  // Before the message box, which would make a new line or send its draft with the same keys.
  const onKey = React.useEffectEvent((event: KeyboardEvent) => {
    const [first] = queued;
    const last = queued.at(-1);
    if (!may || !first || !last || event.isComposing || !root.current) return;
    const inBox =
      event.target instanceof Element &&
      root.current.parentElement?.contains(event.target) &&
      event.target.closest('[contenteditable="true"]');
    const command = commandOf(
      event,
      inBox
        ? {
            composerFocus: true,
            composerEmpty: !inBox.textContent?.trim(),
            turnRunning: working,
            draftThreadRoute: false,
          }
        : undefined,
    );
    const edits = command === "thread.editQueuedMessage" && !editing && !changing.current;
    if (!edits && command !== "thread.steerQueuedMessage") return;
    if (!event.repeat && !reachesControl(event, root.current)) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.repeat) return;
    if (!edits) {
      if (first.turnId !== editing?.turnId) sendNow(first.turnId);
      return;
    }
    setShowAll(true);
    startEdit(last);
  });
  React.useEffect(() => {
    const listen = (event: KeyboardEvent) => onKey(event);
    window.addEventListener("keydown", listen, true);
    return () => window.removeEventListener("keydown", listen, true);
  }, []);

  // Each read gives new objects, and a new list of files would load the images again.
  const filesKey = JSON.stringify(queued.map(({ turnId, files }) => [turnId, files ?? []]));
  const filesOf = React.useMemo(
    () =>
      new Map(
        (JSON.parse(filesKey) as Array<[string, NonNullable<Waiting["files"]>]>).map(
          ([turnId, files]) => [turnId, files.map((file) => ({ ...engineFile(file), url: "" }))],
        ),
      ),
    [filesKey],
  );

  if (!waits) return null;
  // The button that shows the other rows is off with the rest, so a link that only reads gets all rows.
  const folds = may && queued.length > VISIBLE_ROWS;
  const shown = folds && !showAll ? queued.slice(0, VISIBLE_ROWS - 1) : queued;
  return (
    <div ref={root} className={className}>
      <PairedFields call="POST /local/engine/v1/turns/editQueued">
        <MediaUrlContext.Provider value={resolveChatMediaUrl}>
          <PendingMessages
            paused={queued.some(({ held }) => held)}
            streaming={working}
            queued={shown.map(({ turnId, text }) => ({
              id: turnId,
              text,
              extra: { media: filesOf.get(turnId) ?? [] },
            }))}
            steering={[]}
            canPromote
            promoteLabel={working ? undefined : msg("agent.engine_queue.start")}
            busy={busy}
            thumbnails
            fold={
              folds
                ? {
                    label: showAll
                      ? msg("agent.engine_queue.show_fewer")
                      : formatMsg("agent.engine_queue.show_all", { count: queued.length }),
                    expanded: showAll,
                    onToggle: () => setShowAll(!showAll),
                  }
                : undefined
            }
            canEdit={() => true}
            onResume={() => void change("resume")}
            onPromote={sendNow}
            onEdit={(id) => {
              const waiting = queued.find(({ turnId }) => turnId === id);
              if (waiting) startEdit(waiting);
            }}
            onRemove={(id) => void change("cancelQueued", id)}
            onReorderQueued={(ids) => {
              const all = queued.map(({ turnId }) => turnId);
              const move = queueMove(all, [...ids, ...all.slice(shown.length)]);
              if (move) void change("reorderQueued", move.id, move.before);
            }}
            onReorderSteering={() => {}}
          />
        </MediaUrlContext.Provider>
      </PairedFields>
      {editing && (
        <form
          className="mx-3 flex flex-col gap-2 border border-b-0 border-border bg-muted/40 p-2"
          onSubmit={(event) => {
            event.preventDefault();
            void change("editQueued", editing.turnId, editing.text.trim() + (contexts.current.get(editing.turnId) ?? ""));
          }}
        >
          <Textarea
            autoFocus
            dir="auto"
            rows={3}
            aria-label={msg("agent.pending.edit")}
            value={editing.text}
            onChange={(event) => setEdit({ ...editing, text: event.target.value })}
          />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" size="xs" onClick={() => setEdit(null)}>
              {msg("agent.engine_queue.cancel")}
            </Button>
            <Button type="submit" size="xs" disabled={!editing.text.trim()}>
              {msg("agent.engine_queue.save")}
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}
