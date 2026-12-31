// Client for the chat media routes (SKY-707): upload, delete, and read back
// the images, video and audio a user attaches in the setup chat.
//
// Stored files need the bearer token, so an <img src> cannot load them
// directly. The page fetches each file once as a blob and plays it from an
// object URL.

import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";
import { msg, type MessageKey } from "@/shared/lib/messages";
import type { MediaAttachment, MediaKind } from "@/shared/ui/agent/media-attachments";
import type { ToolMedia } from "./types";

/** The upload limit for each kind; the server checks the same numbers. */
export const MAX_MEDIA_BYTES: Record<MediaKind, number> = {
  image: 3 * 1024 * 1024,
  audio: 20 * 1024 * 1024,
  video: 50 * 1024 * 1024,
};

/** The most files one message can carry; the server checks the same number. */
export const MAX_MEDIA_PER_MESSAGE = 20;

export interface StoredMedia {
  id: string;
  name: string;
  kind: MediaAttachment["kind"];
}

// The read route sends no name, and a CLI needs one for a file in a message.
const known = new Map<string, StoredMedia>();
/** Files that Skynet does not store itself, by id. */
const readers = new Map<string, () => Promise<Blob>>();

/** A file that this page uploaded, or that `keepMedia` got. */
export const knownMedia = (id: string): StoredMedia | undefined => known.get(id);

/** Tell this page about a stored file that an earlier page load uploaded. */
export const rememberMedia = (media: StoredMedia): void => void known.set(media.id, media);

/** Lets a file card show a file from another store, such as the local chat engine. */
export function keepMedia(media: StoredMedia, read: () => Promise<Blob>): void {
  known.set(media.id, media);
  readers.set(media.id, read);
}

/** A failed media request; ``status`` is the HTTP status, 0 for a network failure. */
export class ChatMediaError extends Error {
  constructor(readonly status: number) {
    super(`chat media request failed (${status})`);
  }
}

/**
 * Upload one file; the server finds a media file's type from its bytes. An
 * ``original`` is stored whatever its type; its name decides whether it must
 * be a real PDF, DOCX or XLSX.
 */
export async function uploadChatMedia(
  file: File,
  { original = false }: { original?: boolean } = {},
): Promise<StoredMedia> {
  const body = new FormData();
  body.append("file", file, file.name);
  // An attached file's original is stored whatever its type (SKY-782).
  if (original) body.append("original", "true");
  // The browser escapes '"', CR and LF in a multipart filename; the field
  // keeps the name exact, so the server types the original by the viewer's key.
  body.append("name", file.name);
  const res = await fetchWithAuthRetry(apiUrl("/agent/media"), { method: "POST", body }).catch(
    () => null,
  );
  if (!res?.ok) throw new ChatMediaError(res?.status ?? 0);
  const data = (await res.json()) as StoredMedia;
  known.set(data.id, data);
  return { id: data.id, name: data.name, kind: data.kind };
}

/** Delete one stored file. A failure is silent: the server drops old files on its own. */
export async function deleteChatMedia(id: string): Promise<void> {
  await fetchWithAuthRetry(apiUrl(`/agent/media/${encodeURIComponent(id)}`), {
    method: "DELETE",
  }).catch(() => null);
}

// Object URLs this page made and has not freed. A URL outside this set is
// from an earlier page load (a restored setup chat), so it is dead.
const liveUrls = new Set<string>();
const fetched = new Map<string, Promise<string>>();
// Local URLs of sent files. The sent turn plays from them until the panel shows another chat.
const sentUrls = new Set<string>();

/** Make an object URL for a local file and track it as live. */
export function localMediaUrl(file: Blob): string {
  const url = URL.createObjectURL(file);
  liveUrls.add(url);
  return url;
}

/** Keep the local URLs of sent files until the panel shows another chat. */
export function markMediaSent(urls: readonly string[]): void {
  for (const url of urls) if (liveUrls.has(url)) sentUrls.add(url);
}

/** Free an object URL from ``localMediaUrl``. */
export function freeMediaUrl(url: string): void {
  if (!liveUrls.delete(url)) return;
  URL.revokeObjectURL(url);
}

const IMAGE_PROBLEMS: Record<string, MessageKey> = {
  too_large: "agent.tool.image.too_large",
  storage_full: "agent.tool.image.storage_full",
  unreadable: "agent.tool.image.unreadable",
  not_saved: "agent.tool.image.not_saved",
};

/** The images of a tool call; one that was not stored says why. */
export function toolCallImages(media: unknown): MediaAttachment[] {
  const stored = Array.isArray(media) ? (media as ToolMedia[]) : [];
  return stored.map((m, i): MediaAttachment => {
    const file = { id: m.id ?? `problem-${i}`, name: m.name ?? "image", kind: m.kind, url: "" };
    if (!m.id) return { ...file, problem: msg(IMAGE_PROBLEMS[m.problem ?? ""] ?? "agent.tool.image.not_saved") };
    return { ...file, width: m.width, height: m.height };
  });
}

/** A URL that plays the attachment: its own when live, else the stored file fetched by id. */
export function resolveChatMediaUrl(media: MediaAttachment): Promise<string> {
  if (liveUrls.has(media.url)) return Promise.resolve(media.url);
  let pending = fetched.get(media.id);
  if (!pending) {
    pending = fetchChatMedia(media.id).then(localMediaUrl);
    // A failed fetch is not cached, so a later render can try again.
    pending.catch(() => fetched.delete(media.id));
    fetched.set(media.id, pending);
  }
  return pending;
}

/**
 * A resolver for the files of a shared chat. The reader does not own them, so
 * each file loads through the share link, which checks the reader's access.
 */
export function sharedChatMediaResolver(
  token: string,
): (media: MediaAttachment) => Promise<string> {
  return (media) => {
    const key = `share:${token}:${media.id}`;
    let pending = fetched.get(key);
    if (!pending) {
      const path = `/agent/share/${encodeURIComponent(token)}/media/${encodeURIComponent(media.id)}`;
      pending = fetchWithAuthRetry(apiUrl(path), {}).then(async (res) => {
        if (!res.ok) throw new ChatMediaError(res.status);
        return localMediaUrl(await res.blob());
      });
      pending.catch(() => fetched.delete(key));
      fetched.set(key, pending);
    }
    return pending;
  };
}

/** Fetch a stored file's bytes, to upload them again as a new draft file. */
export async function fetchChatMedia(id: string): Promise<Blob> {
  const read = readers.get(id);
  if (read) return read();
  const res = await fetchWithAuthRetry(apiUrl(`/agent/media/${encodeURIComponent(id)}`), {}).catch(
    () => null,
  );
  if (!res?.ok) throw new ChatMediaError(res?.status ?? 0);
  return res.blob();
}

/**
 * Free the object URLs of the files a chat shows: the stored files fetched for display and
 * the local URLs of sent files. The panel calls it when it shows another chat, so these URLs
 * never outlive one chat. A chat shown again fetches its files by id.
 */
export function freeChatMediaUrls(): void {
  // A fetch still in flight frees its URL when it lands.
  for (const pending of fetched.values()) pending.then(freeMediaUrl, () => {});
  fetched.clear();
  for (const url of sentUrls) freeMediaUrl(url);
  sentUrls.clear();
}
