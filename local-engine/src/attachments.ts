/** Gives T3 the files of a message or of an answer. */
import type { T3Connection } from "./connection.ts";
import { id, WS_METHODS, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type Attachment, type SnapShotElement, type SnapShotSource } from "./types.ts";

/** T3's type also has a form for kinds that it adds later, and an answer does not take that form. */
export type Stored = Extract<RpcSuccess<typeof WS_METHODS.assetsPersistChatAttachments>["attachments"][number], { readonly type: "image" | "file" }>;

/** T3 takes only these as pictures. Other pictures go as files. */
const IMAGE_TYPES: ReadonlySet<string> = new Set(["image/gif", "image/jpeg", "image/png", "image/webp"]);
const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const MAX_APP = 255;
const MAX_TITLE = 1_000;
const MAX_TEXT = 32_000;

type StoredElement = Omit<SnapShotElement, "bounds" | "children"> & { bounds: NonNullable<SnapShotElement["bounds"]> | null; children: StoredElement[] };

const toElement = ({ bounds, children, ...rest }: SnapShotElement): StoredElement => ({ ...rest, bounds: bounds ?? null, children: children.map(toElement) });

/** T3 refuses the whole message for a larger tree, so then the text goes alone. */
const toTree = (tree: NonNullable<SnapShotSource["tree"]>) => {
  const stored = { format: "element-tree" as const, coordinateSpace: "captured-image" as const, ...tree, root: toElement(tree.root) };
  return JSON.stringify(stored).length > MAX_TEXT ? undefined : stored;
};

/** T3 puts this in the prompt beside the picture. It takes no window without an app name. */
const toSource = ({ app, title, capturedAt, text, tree }: SnapShotSource) => {
  const appName = app.trim().slice(0, MAX_APP).trim();
  if (!appName) return {};
  const elements = tree && toTree(tree);
  const shown = text?.text.trim().slice(0, MAX_TEXT).trim();
  return {
    source: {
      kind: "snap-shot" as const,
      capturedAt,
      appName,
      windowTitle: title.trim().slice(0, MAX_TITLE).trim(),
      ...(elements ? { accessibility: elements } : shown ? { accessibility: { format: "flat-text" as const, text: shown, truncated: text!.truncated || text!.text.trim().length > MAX_TEXT } } : {}),
    },
  };
};

const storeImage = async (connection: T3Connection, chatId: string, messageId: string, image: Attachment): Promise<Stored> => {
  const { attachments } = await connection.call(WS_METHODS.assetsPersistChatAttachments, {
    threadId: id<never>(chatId),
    messageId: id(messageId),
    attachments: [{
      type: "image",
      name: image.name,
      mimeType: image.mimeType,
      sizeBytes: image.data.byteLength,
      dataUrl: `data:${image.mimeType};base64,${Buffer.from(image.data).toString("base64")}`,
    }],
  });
  // T3 stores the bytes only, so the message itself carries the window.
  return { ...(attachments[0] as Stored), ...(image.source ? toSource(image.source) : {}) } as Stored;
};

const storeFile = async (connection: T3Connection, file: Attachment): Promise<Stored> => {
  const about = { type: "file" as const, name: file.name, mimeType: file.mimeType, sizeBytes: file.data.byteLength };
  const upload = await connection.call(WS_METHODS.attachmentsCreateUploadUrl, about);
  // The URL carries its own signature, so the sign-in stays out of this request.
  const response = await fetch(new URL(upload.relativeUrl, connection.http.baseUrl), {
    method: "POST",
    headers: { "content-type": "application/octet-stream" },
    body: new Uint8Array(file.data),
  }).catch((cause: unknown) => {
    throw new LocalChatError("disconnected", `Could not upload ${file.name}: ${String(cause)}`);
  });
  if (!response.ok) throw new LocalChatError("refused", `Could not upload ${file.name}: ${(await response.text()) || response.status}`);
  return { ...about, id: upload.attachmentId };
};

/** One after the other: T3 stores them in the order of the message. */
export async function storeAttachments(connection: T3Connection, chatId: string, messageId: string, files: ReadonlyArray<Attachment>): Promise<Stored[]> {
  const stored: Stored[] = [];
  for (const file of files) {
    const image = IMAGE_TYPES.has(file.mimeType) && file.data.byteLength <= MAX_IMAGE_BYTES;
    stored.push(await (image ? storeImage(connection, chatId, messageId, file) : storeFile(connection, file)));
  }
  return stored;
}
