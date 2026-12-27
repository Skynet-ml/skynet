/** Read a project file's bytes, for a download, a file copy or an image preview. */

import type { RepoHost } from "./api";

/** The most bytes one read takes; the backend's `RAW_FILE_MAX_BYTES` is the same. */
export const FILE_BYTES_MAX = 25 * 1024 * 1024;

/** Where a project's files are: a folder on this computer, or a hosted repository. */
export type FileSource =
  | { kind: "local"; folder: string }
  | { kind: "host"; host: RepoHost; repository: string; ref: string };

/** Why a read gave no bytes. */
export class FileReadError extends Error {
  readonly reason: "too_large" | "failed";
  constructor(reason: "too_large" | "failed") {
    super(reason);
    this.reason = reason;
  }
}

/** The API path of one file's bytes. */
export function rawFilePath(source: FileSource, path: string): string {
  if (source.kind === "local")
    return `/connectors/local/raw?${new URLSearchParams({ path: source.folder, file: path })}`;
  const { host, repository, ref } = source;
  return `/connectors/${host}/raw?${new URLSearchParams({ repo: repository, ref, path })}`;
}

/**
 * Read a response to its end, under the size limit.
 *
 * Args:
 *   res: The answer of the raw file route.
 *   onProgress: Gets the percent read, or null when the size is not known.
 *
 * Returns:
 *   The file's bytes. Throws FileReadError for a refused or too large file.
 */
export async function readBytes(
  res: Response,
  onProgress?: (percent: number | null) => void,
): Promise<Uint8Array<ArrayBuffer>> {
  if (res.status === 413) throw new FileReadError("too_large");
  if (!res.ok || !res.body) throw new FileReadError("failed");
  const total = Number(res.headers.get("content-length")) || 0;
  const reader = res.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    if (total > FILE_BYTES_MAX || size > FILE_BYTES_MAX) {
      void reader.cancel().catch(() => undefined);
      throw new FileReadError("too_large");
    }
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    size += value.length;
    onProgress?.(total ? Math.min(100, Math.floor((size / total) * 100)) : null);
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, at);
    at += chunk.length;
  }
  return bytes;
}
