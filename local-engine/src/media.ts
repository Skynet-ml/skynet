/** Images, video, sound and attachments of a chat, as bytes. T3's signed addresses stay in this process. */
import type { Context } from "./context.ts";
import { ORCHESTRATION, WS_METHODS, id, type RpcInput } from "./t3.ts";
import { LocalChatError, type MediaApi } from "./types.ts";

const MAX_BYTES = 25 * 1024 * 1024;
type Resource = RpcInput<typeof WS_METHODS.assetsCreateUrl>["resource"];

export async function fetchAsset(connection: Context["connection"], resource: Resource) {
  const { relativeUrl } = await connection.call(WS_METHODS.assetsCreateUrl, { resource });
  const response = await fetch(new URL(relativeUrl, connection.http.baseUrl)).catch((cause: unknown) => {
    throw new LocalChatError("disconnected", "The T3 server did not send the file.", { cause });
  });
  const tooLarge = () => new LocalChatError("refused", "The file is larger than 25 MB.", { reason: "too_large" });
  if (!response.ok || !response.body) {
    await response.body?.cancel();
    throw new LocalChatError("not_found", `The T3 server has no such file (${response.status}).`);
  }
  if (Number(response.headers.get("content-length") ?? 0) > MAX_BYTES) {
    await response.body.cancel();
    throw tooLarge();
  }
  const parts: Uint8Array[] = [];
  let size = 0;
  for await (const part of response.body) {
    size += part.byteLength;
    // Leaves the loop, which also cancels the download.
    if (size > MAX_BYTES) throw tooLarge();
    parts.push(part);
  }
  return { mimeType: (response.headers.get("content-type") ?? "application/octet-stream").split(";")[0]!, base64: Buffer.concat(parts).toString("base64") };
}

export function createMedia({ connection, shell }: Context): MediaApi {
  return {
    async readFile(chatId, path) {
      await shell.ready();
      shell.thread(chatId);
      return fetchAsset(connection, { _tag: "media-file", threadId: id(chatId), path });
    },

    async attachments(chatId) {
      await shell.ready();
      shell.thread(chatId);
      const { messages } = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId), fields: ["messages"] });
      return messages.flatMap((message) =>
        (message.attachments ?? []).map((attachment) => ({
          messageId: message.id,
          id: attachment.id,
          name: attachment.name,
          mimeType: attachment.mimeType,
          size: attachment.sizeBytes,
        })),
      );
    },

    readAttachment({ id: attachmentId, name, mimeType }) {
      return fetchAsset(connection, { _tag: "attachment", attachmentId, fileName: name, mimeType });
    },
  };
}
