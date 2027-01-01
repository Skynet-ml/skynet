import type { MediaFile } from "../types";
import { engineCall } from "./client";

/** An image file that a reply of a chat names, as a data URL. */
export async function engineImage(chatId: string, path: string): Promise<string> {
  const { mimeType, base64 } = await engineCall<MediaFile>("media", "readFile", chatId, path);
  if (!mimeType.startsWith("image/")) throw new Error("not an image");
  return `data:${mimeType};base64,${base64}`;
}
