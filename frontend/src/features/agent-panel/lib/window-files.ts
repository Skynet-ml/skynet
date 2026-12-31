/** Files that stay in this window until their message or answer goes to a chat of the engine. */
import { engineCall } from "@/features/local-engine";
import type { LinkedFile } from "@/features/local-engine/types";
import { sourceOf } from "@/features/snap-shot/sources";
import type { MediaAttachment } from "@/shared/ui/agent/media-attachments";
import type { AttachedFile } from "@/shared/ui/agent/pasted-text";

import { engineFiles } from "./engine-turn-input";

/** T3 takes these types as images, and each other file as a file. */
const IMAGE_TYPES: readonly string[] = ["image/gif", "image/jpeg", "image/png", "image/webp"];
/** One call to the engine cannot hold the largest file. */
const PIECE_BYTES = 8 * 1024 * 1024;

/** `group` is the message or the question of the file. */
export type WindowFile = { file: File; group: string } & (
  | { media: MediaAttachment }
  | { card: AttachedFile & { id: string }; original?: MediaAttachment }
);

export const idOf = (each: WindowFile) => ("media" in each ? each.media : each.card).id;
const typeOf = (file: File) => file.type.split(";")[0] || "application/octet-stream";
export const isImage = (file: File) => IMAGE_TYPES.includes(typeOf(file));

/** The bytes as base64. */
const read = (file: Blob) =>
  new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^[^,]*,/, ""));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });

async function store(chatId: string, file: File): Promise<LinkedFile> {
  const about = { uploadId: crypto.randomUUID(), name: file.name, mimeType: typeOf(file), sizeBytes: file.size };
  for (let offset = 0; ; offset += PIECE_BYTES) {
    const data = await read(file.slice(offset, offset + PIECE_BYTES));
    const stored = await engineCall<LinkedFile | null>("movedChat", "addFile", chatId, { ...about, offset, data });
    if (stored) return stored;
    if (offset + PIECE_BYTES >= file.size) throw new Error("The file was not stored.");
  }
}

/** The files as the engine takes them. `stored` keeps those that are already there, so a repeat does not send them again. */
export async function sendableFiles(chatId: string, files: readonly File[], stored: Map<File, LinkedFile>) {
  for (const file of files) if (!isImage(file) && !stored.has(file)) stored.set(file, await store(chatId, file));
  const attachments = await Promise.all(
    files.filter(isImage).map(async (file) => {
      const source = sourceOf(file.name);
      return { name: file.name, mimeType: typeOf(file), data: await read(file), ...(source ? { source } : {}) };
    }),
  );
  const uploads = files.flatMap((file) => stored.get(file) ?? []);
  return { ...(attachments.length ? { attachments } : {}), ...(uploads.length ? { uploads } : {}) };
}

/** The files of the open answers by id, because an answer names its files by id. */
export const windowFiles = new Map<string, File>();

/** The files of an answer as the engine takes them, by question. `media` has the ids of each question. */
export async function answerFiles(chatId: string, media: Readonly<Record<string, readonly string[]>>) {
  const attachments: Record<string, NonNullable<Awaited<ReturnType<typeof engineFiles>>>> = {};
  const uploads: Record<string, LinkedFile[]> = {};
  // Read before the first wait: the card can go away while the files are sent.
  const questions = Object.entries(media).map(([question, ids]) => ({
    question,
    files: ids.flatMap((id) => windowFiles.get(id) ?? []),
    ids: ids.filter((id) => !windowFiles.has(id)),
  }));
  for (const { question, files, ids } of questions) {
    const own = await sendableFiles(chatId, files, new Map());
    const images = [...(own.attachments ?? []), ...(await engineFiles(ids))];
    if (images.length) attachments[question] = images;
    if (own.uploads) uploads[question] = own.uploads;
  }
  return {
    ...(Object.keys(attachments).length ? { attachments } : {}),
    ...(Object.keys(uploads).length ? { uploads } : {}),
  };
}
