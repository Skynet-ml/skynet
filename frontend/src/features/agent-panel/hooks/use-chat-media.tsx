"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import { MAX_ATTACHMENT_MB } from "@/shared/ui/agent/file-attachments";
import { attachmentPath, fitOriginals, originalFormat } from "@/shared/ui/agent/file-originals";
import {
  mediaKind,
  type MediaAttachment,
  type MediaKind,
} from "@/shared/ui/agent/media-attachments";
import {
  ChatMediaError,
  MAX_MEDIA_BYTES,
  MAX_MEDIA_PER_MESSAGE,
  deleteChatMedia,
  fetchChatMedia,
  freeMediaUrl,
  localMediaUrl,
  markMediaSent,
  uploadChatMedia,
} from "../lib/chat-media";

/** A file in the composer: it plays from its local URL and goes out by its stored id. */
interface DraftMedia {
  localId: string;
  /** The id of the chat draft this file is in. */
  chat: string;
  name: string;
  kind: MediaKind;
  url: string;
  /** The stored file's id; null while the upload runs. */
  serverId: string | null;
  /** The upload failed; the tile stays, marked, until the user removes it. */
  failed: boolean;
  /** The size of the file that uploads. */
  bytes?: number;
  /** A sent message holds the file, so the draft never deletes it or frees its URL. */
  kept?: true;
}

/** The stored original of an attached file in the draft (SKY-735, SKY-782). It has no tile. */
interface DraftOriginal {
  localId: string;
  /** The id of the chat draft this original is in. */
  chat: string;
  name: string;
  /** The id of the draft file card this original belongs to. */
  card: string;
  /** What the draft's viewer shows: the local file, by its object URL. One
   *  object for the original's life, so an upload that ends does not reload it. */
  shown: MediaAttachment;
  /** The stored file's id; null while the upload runs. */
  serverId: string | null;
  /** The name the server stored, which the file's workspace path uses. */
  storedName: string | null;
  /** As in ``DraftMedia``. */
  bytes?: number;
  /** As in ``DraftMedia``. */
  kept?: true;
}

/** A file that goes with the draft and where its upload stands. */
export interface DraftUpload {
  id: string;
  bytes: number;
  stored: boolean;
}

/** The draft's file cards; each card's ``id`` links its original. */
type DraftFiles = ReadonlyArray<{ id?: string }>;

export interface ChatMediaDraft {
  /** The tiles to show in the composer, keyed by local id. */
  tiles: readonly MediaAttachment[];
  /** The originals that go with ``files`` on Send, keyed by local id, which the draft's viewer shows. */
  shownOriginals: (files: DraftFiles) => readonly MediaAttachment[];
  /** Upload picked, pasted or dropped media files. */
  addFiles: (files: File[]) => void;
  /** Store the original of each attached file, linked to its file card; the viewer draws a PDF, DOCX or XLSX one. ``chat`` is another chat's draft id. */
  addOriginals: (files: ReadonlyArray<{ file: File; card: string }>, chat?: string) => void;
  /** Take a tile out of the draft, with Undo; the stored file goes when the toast closes. */
  remove: (localId: string) => void;
  /** The files to send with ``files``, by stored id, originals last; null while an upload still runs. */
  ready: (files: DraftFiles) => MediaAttachment[] | null;
  /** The workspace path of each card in ``files``, in order, or null (SKY-781). */
  filePaths: (files: DraftFiles) => Array<string | null>;
  /** Why Send must wait for ``files``: an upload runs or failed. Null when the files can go. */
  blocked: (files: DraftFiles) => string | null;
  /** The files that go with ``files``, but not the failed ones. */
  uploads: (files: DraftFiles) => DraftUpload[];
  /** Restored files still load, before they upload again. */
  restoring: boolean;
  /**
   * Empty the draft after ``files`` went. The sent files stay stored; their
   * URLs go on a chat switch. An original that did not go is deleted.
   */
  clear: (files: DraftFiles) => void;
  /** Upload a sent message's files again into an empty draft, as a fork puts back its text. */
  restore: (media: readonly MediaAttachment[], chat?: string) => void;
  /** The draft has tiles, or restored files that still load. A stored original belongs to a card in the text. */
  holds: (chat: string) => boolean;
  /** Delete every file of a deleted chat's draft. */
  discard: (chat: string) => void;
  /**
   * Add the files a sent message of this chat holds, by their stored ids. A rewind
   * replaces that message, so its files need no second upload.
   */
  adopt: (media: readonly MediaAttachment[]) => void;
  /** Take adopted files out of the draft again, by the same ids; they stay stored. */
  release: (ids: readonly string[]) => void;
}

/** The toast for a failed upload, from the server's status. */
function uploadError(name: string, err: unknown): string {
  const status = err instanceof ChatMediaError ? err.status : 0;
  if (status === 415) return msg("agent.media.unsupported", { name });
  if (status === 413) return msg("agent.media.too_large", { name });
  if (status === 409) return msg("agent.media.quota");
  return msg("agent.media.upload_failed", { name });
}

/**
 * Free the queued local URLs that a committed draft no longer shows, and give
 * back the rest. React can run an older commit's effects after a URL is queued,
 * and that commit still shows the URL.
 */
function freeUnshown(
  queued: readonly string[],
  shown: ReadonlyArray<{ shown: { url: string } }>,
): string[] {
  const held = new Set(shown.map((o) => o.shown.url));
  for (const url of queued) if (!held.has(url)) freeMediaUrl(url);
  return queued.filter((url) => held.has(url));
}

/**
 * The originals that go with ``files``: one for each card still in the draft,
 * in their order, within ``room`` places. An original whose card left stays
 * out, so a card that leaves takes its original with it (SKY-782).
 */
function sendable(
  files: DraftFiles,
  originals: readonly DraftOriginal[],
  room: number,
): DraftOriginal[] {
  const cards = new Set(files.flatMap((f) => (f.id ? [f.id] : [])));
  const linked = originals.filter((o) => {
    if (!cards.has(o.card)) return false;
    cards.delete(o.card);
    return true;
  });
  return fitOriginals(linked, room);
}

/** The files of one chat's draft. */
const inChat = <T extends { chat: string }>(files: readonly T[], chat: string): T[] =>
  files.filter((file) => file.chat === chat);

/**
 * The image, video and audio files in the composer draft (SKY-707).
 *
 * One list holds the files of every chat's draft, so an upload that ends after
 * a chat change still finds its file. What the hook returns is about
 * ``draftId``, the draft on screen, unless a call names another one.
 */
export function useChatMedia(draftId = ""): ChatMediaDraft {
  const [allItems, setItems] = React.useState<readonly DraftMedia[]>([]);
  // The handlers read the latest list between renders, as uploads end out of order.
  const itemsRef = React.useRef<readonly DraftMedia[]>([]);
  // Tiles taken out whose Undo toast is still open.
  const removedRef = React.useRef(new Map<string, DraftMedia>());
  // The drafts whose chat was deleted. A file read can end after that.
  const goneRef = React.useRef(new Set<string>());
  const originalsRef = React.useRef<DraftOriginal[]>([]);
  const [draftOriginals, setDraftOriginals] = React.useState<readonly DraftOriginal[]>([]);
  const syncOriginals = React.useCallback((next: DraftOriginal[]) => {
    originalsRef.current = next;
    setDraftOriginals(next);
  }, []);
  // Local URLs of originals that left the draft. The viewer can still show one
  // until the draft without it commits, so this effect frees them after that.
  const unshownRef = React.useRef<string[]>([]);
  React.useEffect(() => {
    unshownRef.current = freeUnshown(unshownRef.current, draftOriginals);
  }, [draftOriginals]);
  // The drafts whose restored files still load; Send waits for them.
  const [restoringIn, setRestoringIn] = React.useState<readonly string[]>([]);
  const restoringRef = React.useRef<readonly string[]>([]);
  const setRestoring = React.useCallback((next: readonly string[]) => {
    restoringRef.current = next;
    setRestoringIn(next);
  }, []);
  // A newer restore or a closed panel makes an older restore drop its files.
  const restoreRef = React.useRef(new Map<string, number>());
  // The composer reads a file before it adds the original, and a toast outlives the
  // panel, so a call can come after the unmount cleanup that frees the draft.
  const closedRef = React.useRef(false);

  const update = React.useCallback(
    (next: (prev: readonly DraftMedia[]) => readonly DraftMedia[]) => {
      itemsRef.current = next(itemsRef.current);
      setItems(itemsRef.current);
    },
    [],
  );

  const upload = React.useCallback(
    (item: DraftMedia, file: File) => {
      uploadChatMedia(file)
        .then((stored) => {
          // The server takes a PDF or Office file from any upload as a document,
          // which the agent never sees. A media tile holding one has no file to send.
          if (stored.kind !== "document") return stored;
          void deleteChatMedia(stored.id);
          throw new ChatMediaError(415);
        })
        .then(
          (stored) => {
            const removed = removedRef.current.get(item.localId);
            if (itemsRef.current.some((m) => m.localId === item.localId)) {
              update((prev) =>
                prev.map((m) => (m.localId === item.localId ? { ...m, serverId: stored.id } : m)),
              );
            } else if (removed) {
              removed.serverId = stored.id;
            } else {
              // The tile was removed for good while it uploaded.
              void deleteChatMedia(stored.id);
            }
          },
          (err: unknown) => {
            if (closedRef.current) return;
            // The tile stays with a failed mark, so the user sees which file did not go.
            const removed = removedRef.current.get(item.localId);
            if (removed) removed.failed = true;
            update((prev) =>
              prev.map((m) => (m.localId === item.localId ? { ...m, failed: true } : m)),
            );
            toast.error(uploadError(item.name, err));
          },
        );
    },
    [update],
  );

  const addFiles = React.useCallback(
    (files: File[]) => {
      const room = MAX_MEDIA_PER_MESSAGE - inChat(itemsRef.current, draftId).length;
      if (files.length > room)
        toast.error(msg("agent.media.too_many", { max: MAX_MEDIA_PER_MESSAGE }));
      const added: DraftMedia[] = [];
      for (const file of files.slice(0, Math.max(0, room))) {
        const kind = mediaKind(file);
        if (!kind) continue;
        const name = file.name || kind;
        if (file.size > MAX_MEDIA_BYTES[kind]) {
          toast.error(msg("agent.media.too_large", { name }));
          continue;
        }
        const item: DraftMedia = {
          localId: crypto.randomUUID(),
          chat: draftId,
          name,
          kind,
          url: localMediaUrl(file),
          serverId: null,
          failed: false,
          bytes: file.size,
        };
        added.push(item);
        upload(item, file);
      }
      if (added.length) update((prev) => [...prev, ...added]);
    },
    [draftId, update, upload],
  );

  const addOriginals = React.useCallback(
    (files: ReadonlyArray<{ file: File; card: string }>, chat = draftId) => {
      if (closedRef.current || goneRef.current.has(chat)) return;
      // The composer drops a file over the limit first. The server takes no
      // original over it either, so such an upload would only fail.
      const fits = files.filter(({ file }) => file.size <= MAX_ATTACHMENT_MB * 1024 * 1024);
      const added = fits.map(({ file, card }): DraftOriginal => {
        const localId = crypto.randomUUID();
        // The viewer shows a PDF in an unsandboxed frame before the server checks
        // the bytes, so the blob's type is PDF whatever type the file claims.
        const blob =
          originalFormat(file.name) === "pdf"
            ? new Blob([file], { type: "application/pdf" })
            : file;
        return {
          localId,
          chat,
          name: file.name,
          card,
          shown: { id: localId, name: file.name, kind: "document", url: localMediaUrl(blob), card },
          serverId: null,
          storedName: null,
          bytes: file.size,
        };
      });
      syncOriginals([...originalsRef.current, ...added]);
      added.forEach((item, i) => {
        // The file's card still goes, with no path, so the toast tells the user the agent cannot read it.
        const drop = () => {
          if (!originalsRef.current.some((o) => o.localId === item.localId)) return;
          toast.error(msg("agent.media.unreadable", { name: item.name }));
          unshownRef.current.push(item.shown.url);
          syncOriginals(originalsRef.current.filter((o) => o.localId !== item.localId));
        };
        uploadChatMedia(fits[i]!.file, { original: true }).then((stored) => {
          if (!originalsRef.current.some((o) => o.localId === item.localId)) {
            void deleteChatMedia(stored.id);
            return;
          }
          if (stored.kind !== "document") {
            void deleteChatMedia(stored.id);
            drop();
            return;
          }
          syncOriginals(
            originalsRef.current.map((o) =>
              o.localId === item.localId
                ? { ...o, serverId: stored.id, storedName: stored.name }
                : o,
            ),
          );
        }, drop);
      });
    },
    [draftId, syncOriginals],
  );

  const remove = React.useCallback(
    (localId: string) => {
      const item = itemsRef.current.find((m) => m.localId === localId);
      if (!item) return;
      const index = inChat(itemsRef.current, item.chat).indexOf(item);
      update((prev) => prev.filter((m) => m.localId !== localId));
      removedRef.current.set(localId, item);
      let undone = false;
      toast(
        ({ closeToast }) => (
          <span className="flex items-center gap-3">
            <span className="min-w-0 flex-1 truncate">
              {msg("agent.media.removed", { name: item.name })}
            </span>
            <button
              type="button"
              onClick={() => {
                undone = true;
                closeToast();
              }}
              className="shrink-0 cursor-pointer font-semibold text-primary hover:underline focus-visible:underline focus-visible:outline-none"
            >
              {msg("agent.media.undo")}
            </button>
          </span>
        ),
        {
          autoClose: 5000,
          onClose: () => {
            const held = removedRef.current.get(localId);
            removedRef.current.delete(localId);
            if (!held) return;
            // Files added while the toast was open can fill the message; then
            // the Undo fails and the file goes, so a message never passes the limit.
            if (undone && inChat(itemsRef.current, item.chat).length >= MAX_MEDIA_PER_MESSAGE) {
              toast.error(msg("agent.media.too_many", { max: MAX_MEDIA_PER_MESSAGE }));
            } else if (undone && !closedRef.current) {
              update((prev) => {
                // The place is among the chat's own files: other chats' files can go meanwhile.
                const after = inChat(prev, item.chat)[index];
                return prev.toSpliced(after ? prev.indexOf(after) : prev.length, 0, held);
              });
              return;
            }
            if (held.kept) return;
            if (held.serverId) void deleteChatMedia(held.serverId);
            freeMediaUrl(held.url);
          },
        },
      );
    },
    [update],
  );

  const ready = React.useCallback(
    (files: DraftFiles): MediaAttachment[] | null => {
      const current = inChat(itemsRef.current, draftId);
      // A rewind adds a message's files to the ones already in the draft.
      if (current.length > MAX_MEDIA_PER_MESSAGE) return null;
      const originals = sendable(
        files,
        originalsRef.current,
        MAX_MEDIA_PER_MESSAGE - current.length,
      );
      // The agent reads a file only from its stored original, so none may stay out (SKY-781).
      if (originals.length < sendable(files, originalsRef.current, Infinity).length) return null;
      if (current.some((m) => !m.serverId) || originals.some((o) => !o.serverId)) return null;
      const media = current.map((m) => ({
        id: m.serverId!,
        name: m.name,
        kind: m.kind,
        url: m.url,
      }));
      return [
        ...media,
        ...originals.map((o) => ({
          id: o.serverId!,
          name: o.name,
          kind: "document" as const,
          url: "",
          card: o.card,
        })),
      ];
    },
    [draftId],
  );

  const filePaths = React.useCallback(
    (files: DraftFiles) => {
      const room = MAX_MEDIA_PER_MESSAGE - inChat(itemsRef.current, draftId).length;
      const paths = new Map(
        sendable(files, originalsRef.current, room).flatMap((o) =>
          o.serverId && o.storedName !== null
            ? [[o.card, attachmentPath(o.serverId, o.storedName)] as const]
            : [],
        ),
      );
      return files.map((f) => (f.id ? (paths.get(f.id) ?? null) : null));
    },
    [draftId],
  );

  const clear = React.useCallback(
    (files: DraftFiles) => {
      // The originals whose card left, or past the limit, did not go with the message, so they go now.
      const media = inChat(itemsRef.current, draftId);
      const sent = new Set(
        sendable(files, originalsRef.current, MAX_MEDIA_PER_MESSAGE - media.length),
      );
      markMediaSent(media.map((m) => m.url));
      update((prev) => prev.filter((m) => m.chat !== draftId));
      const gone = inChat(originalsRef.current, draftId);
      syncOriginals(originalsRef.current.filter((o) => o.chat !== draftId));
      // A sent original shows from its stored copy, so no local URL outlives the draft.
      for (const o of gone) {
        if (o.kept) continue;
        unshownRef.current.push(o.shown.url);
        if (!sent.has(o) && o.serverId) void deleteChatMedia(o.serverId);
      }
    },
    [draftId, update, syncOriginals],
  );

  const holds = React.useCallback(
    (chat: string) =>
      inChat(itemsRef.current, chat).length > 0 || restoringRef.current.includes(chat),
    [],
  );

  // An upload that ends later finds no file and deletes its stored copy.
  const discard = React.useCallback(
    (chat: string) => {
      goneRef.current.add(chat);
      restoreRef.current.set(chat, (restoreRef.current.get(chat) ?? 0) + 1);
      // An open Undo toast finds no file then.
      const removed = inChat([...removedRef.current.values()], chat);
      for (const m of removed) removedRef.current.delete(m.localId);
      const media = [...inChat(itemsRef.current, chat), ...removed];
      const originals = inChat(originalsRef.current, chat);
      update((prev) => prev.filter((m) => m.chat !== chat));
      syncOriginals(originalsRef.current.filter((o) => o.chat !== chat));
      for (const m of media) if (!m.kept) freeMediaUrl(m.url);
      for (const o of originals) if (!o.kept) unshownRef.current.push(o.shown.url);
      for (const { serverId, kept } of [...media, ...originals])
        if (serverId && !kept) void deleteChatMedia(serverId);
    },
    [update, syncOriginals],
  );

  const restore = React.useCallback(
    (media: readonly MediaAttachment[], chat = draftId) => {
      if (!media.length || inChat(itemsRef.current, chat).length) return;
      const run = (restoreRef.current.get(chat) ?? 0) + 1;
      restoreRef.current.set(chat, run);
      // An original sent before SKY-782 has no card to link, so its file
      // comes back as text only.
      const wanted = media.filter((m) => m.kind !== "document" || m.card);
      if (!wanted.length) return;
      setRestoring([...restoringRef.current, chat]);
      // Each file uploads again as a new draft file. A sent id is the source
      // chat's: the server stores a copy under a new id that the client never learns.
      void Promise.allSettled(wanted.map((m) => fetchChatMedia(m.id))).then((blobs) => {
        const chats = restoringRef.current;
        setRestoring(chats.toSpliced(chats.indexOf(chat), 1));
        // The user added files while these loaded, or the panel closed: the draft is theirs now.
        if (run !== restoreRef.current.get(chat) || inChat(itemsRef.current, chat).length) return;
        // A document is a file's stored original (SKY-735), not a tile. It keeps
        // its card, which the restored text keeps too. One that does not load
        // stays out, and its card goes with no path, so the toast tells the user.
        const originals = wanted.flatMap((m, i) => {
          const got = blobs[i]!;
          if (m.kind !== "document" || !m.card) return [];
          if (got.status === "fulfilled")
            return [
              { file: new File([got.value], m.name, { type: got.value.type }), card: m.card },
            ];
          toast.error(msg("agent.media.unreadable", { name: m.name }));
          return [];
        });
        const added = wanted.flatMap((m, i): Array<{ item: DraftMedia; file: File | null }> => {
          const got = blobs[i]!;
          if (m.kind === "document") return [];
          if (got.status === "rejected") {
            toast.error(msg("agent.media.upload_failed", { name: m.name }));
            // The tile stays, marked, so the user sees which file is missing.
            const item: DraftMedia = {
              localId: crypto.randomUUID(),
              chat,
              name: m.name,
              kind: m.kind,
              url: "",
              serverId: null,
              failed: true,
            };
            return [{ item, file: null }];
          }
          const file = new File([got.value], m.name, { type: got.value.type });
          const item: DraftMedia = {
            localId: crypto.randomUUID(),
            chat,
            name: m.name,
            kind: m.kind,
            url: localMediaUrl(file),
            serverId: null,
            failed: false,
            bytes: file.size,
          };
          return [{ item, file }];
        });
        update((prev) => [...prev, ...added.map((a) => a.item)]);
        for (const { item, file } of added) if (file) upload(item, file);
        if (originals.length) addOriginals(originals, chat);
      });
    },
    [draftId, update, upload, addOriginals, setRestoring],
  );

  const adopt = React.useCallback(
    (media: readonly MediaAttachment[]) => {
      // The stored id is the local id too, so a tile whose URL is dead loads its file by id.
      const held = (m: MediaAttachment) =>
        ({ localId: m.id, chat: draftId, name: m.name, serverId: m.id, kept: true }) as const;
      const inDraft = new Set(
        [...itemsRef.current, ...originalsRef.current].map((file) => file.localId),
      );
      const added = media.filter((m) => !inDraft.has(m.id));
      update((prev) => [
        ...prev,
        ...added.flatMap((m) =>
          m.kind === "document" ? [] : [{ ...held(m), kind: m.kind, url: m.url, failed: false }],
        ),
      ]);
      syncOriginals([
        ...originalsRef.current,
        ...added.flatMap((m) =>
          m.kind === "document" && m.card
            ? [{ ...held(m), card: m.card, shown: m, storedName: m.name }]
            : [],
        ),
      ]);
    },
    [draftId, update, syncOriginals],
  );

  const release = React.useCallback(
    (ids: readonly string[]) => {
      const stays = (m: DraftMedia | DraftOriginal) => !m.kept || !ids.includes(m.localId);
      update((prev) => prev.filter(stays));
      syncOriginals(originalsRef.current.filter(stays));
    },
    [update, syncOriginals],
  );

  // A closed panel frees the local URLs of files still in the draft. An upload
  // that ends later then finds no tile or original and deletes its stored file.
  React.useEffect(() => {
    // StrictMode unmounts and mounts again, so the mount opens the draft again.
    closedRef.current = false;
    const restores = restoreRef.current;
    return () => {
      closedRef.current = true;
      restores.clear();
      for (const m of itemsRef.current) if (!m.kept) freeMediaUrl(m.url);
      for (const o of originalsRef.current) if (!o.kept) freeMediaUrl(o.shown.url);
      for (const url of unshownRef.current.splice(0)) freeMediaUrl(url);
      itemsRef.current = [];
      originalsRef.current = [];
    };
  }, []);

  const items = React.useMemo(() => inChat(allItems, draftId), [allItems, draftId]);
  const restoring = restoringIn.includes(draftId);
  const tiles = React.useMemo(
    () =>
      items.map((m) => ({
        id: m.localId,
        name: m.name,
        kind: m.kind,
        url: m.url,
        ...(m.failed
          ? { status: "failed" as const }
          : m.serverId
            ? {}
            : { status: "uploading" as const }),
      })),
    [items],
  );
  // The same originals that ``ready`` sends, so a tile never shows an original
  // that stays out of the message.
  const shownOriginals = React.useCallback(
    (files: DraftFiles) =>
      sendable(files, draftOriginals, MAX_MEDIA_PER_MESSAGE - items.length).map((o) => o.shown),
    [draftOriginals, items.length],
  );
  // An original whose card left does not go, so its upload does not hold Send.
  const blocked = React.useCallback(
    (files: DraftFiles) => {
      const sent = sendable(files, draftOriginals, MAX_MEDIA_PER_MESSAGE - items.length);
      return items.some((m) => m.failed)
        ? msg("agent.media.remove_failed")
        : items.length > MAX_MEDIA_PER_MESSAGE ||
            sent.length < sendable(files, draftOriginals, Infinity).length
          ? msg("agent.media.too_many", { max: MAX_MEDIA_PER_MESSAGE })
          : restoring || items.some((m) => !m.serverId) || sent.some((o) => !o.serverId)
            ? msg("agent.media.uploading")
            : null;
    },
    [items, restoring, draftOriginals],
  );
  const uploads = React.useCallback(
    (files: DraftFiles) =>
      [
        ...items.filter((m) => !m.failed),
        ...sendable(files, draftOriginals, MAX_MEDIA_PER_MESSAGE - items.length),
      ].map((f) => ({ id: f.localId, bytes: f.bytes ?? 0, stored: f.serverId !== null })),
    [items, draftOriginals],
  );

  return {
    tiles,
    shownOriginals,
    addFiles,
    addOriginals,
    remove,
    ready,
    filePaths,
    blocked,
    uploads,
    restoring,
    clear,
    restore,
    holds,
    discard,
    adopt,
    release,
  };
}
