/** The files that the engine keeps with a chat's messages, for the same file cards as every other chat. */
import { engineCall } from "@/features/local-engine";
import type { MediaApi, MediaFile } from "@/features/local-engine/types";
import { keepMedia, type StoredMedia } from "./chat-media";

type EngineAttachment = Awaited<ReturnType<MediaApi["attachments"]>>[number];

const kindOf = (mimeType: string): StoredMedia["kind"] => {
  const [type] = mimeType.split("/");
  return type === "image" || type === "video" || type === "audio" ? type : "document";
};

type EngineFile = Pick<EngineAttachment, "id" | "name" | "mimeType">;

async function read({ id, name, mimeType }: EngineFile): Promise<Blob> {
  const file = await engineCall<MediaFile>("media", "readAttachment", { id, name, mimeType });
  return new Blob([Uint8Array.from(atob(file.base64), (char) => char.charCodeAt(0))], { type: file.mimeType });
}

/** One file of the engine as a file card shows it. */
export function engineFile(file: EngineFile): StoredMedia {
  const media = { id: file.id, name: file.name, kind: kindOf(file.mimeType) };
  keepMedia(media, () => read(file));
  return media;
}

/** The files of a chat by the id of their message. A chat stays readable when the engine cannot list them. */
export async function engineMedia(chatId: string): Promise<Map<string, StoredMedia[]>> {
  const files = await engineCall<EngineAttachment[]>("media", "attachments", chatId).catch(() => []);
  const byMessage = new Map<string, StoredMedia[]>();
  for (const file of files) {
    byMessage.set(file.messageId, [...(byMessage.get(file.messageId) ?? []), engineFile(file)]);
  }
  return byMessage;
}
