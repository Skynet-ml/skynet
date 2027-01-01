/** The project files of an engine chat, in the shapes that the files view of a local folder reads. */
import type { FolderMatch, GithubFileResponse } from "@/shared/lib/api";

import { EngineError, engineCall } from "./lib/client";
import type { EngineFile } from "./lib/files-types";

export interface ProjectFile extends GithubFileResponse {
  /** The version that a save replaces; null for a file that cannot change here. */
  revision: string | null;
  /** A picture, a video or a sound, as a data address. */
  media: { kind: "image" | "video" | "audio"; url: string } | null;
}

/** A file or a folder that Git ignores. */
export interface IgnoredEntry {
  path: string;
  kind: "file" | "directory";
}

export interface FileSource {
  /** Without the files that Git ignores. */
  tree: () => Promise<{ entries: ReadonlyArray<{ path: string }> }>;
  /** What Git ignores directly in one folder; the empty path is the root. An ignored folder can hold very many files, so each level loads when it opens. */
  ignored: ((folder: string) => Promise<readonly IgnoredEntry[]>) | null;
  read: (path: string) => Promise<ProjectFile>;
  search: (
    text: string,
    signal: AbortSignal,
  ) => Promise<{ matches: FolderMatch[]; truncated: boolean; ignored?: readonly string[] }>;
  /** Writes the file, unless it changed after the given version. */
  save: ((path: string, text: string, revision: string) => Promise<{ revision: string }>) | null;
}

const MEDIA = /\.(?:png|jpe?g|gif|webp|avif|bmp|ico|mp4|webm|mov|m4v|mp3|wav|ogg|m4a|flac)$/i;
// Environment files hold keys, and the folder view never shows them.
const isPrivate = (path: string) => path.split("/").some((part) => part.startsWith(".env"));

/** Reads and writes the files of the folder or worktree that the chat works in. */
export function engineFiles(chatId: string): FileSource {
  const none = { text: null, binary: false, too_large: false, missing: false, revision: null, media: null };
  return {
    tree: async () => {
      const { entries } = await engineCall<{
        entries: ReadonlyArray<{ path: string; kind: "file" | "directory" }>;
      }>("files", "list", chatId);
      return { entries: entries.filter((each) => each.kind === "file" && !isPrivate(each.path)) };
    },
    ignored: async (folder) => {
      const { entries } = await engineCall<{
        entries: ReadonlyArray<IgnoredEntry & { ignored?: true }>;
      }>("files", "list", chatId, folder);
      return entries.filter((each) => each.ignored && !isPrivate(each.path));
    },
    read: async (path) => {
      if (isPrivate(path)) return { ...none, path };
      if (MEDIA.test(path)) {
        const { mimeType, base64 } = await engineCall<{ mimeType: string; base64: string }>(
          "media",
          "readFile",
          chatId,
          path,
        );
        const kind = mimeType.split("/")[0];
        return kind === "image" || kind === "video" || kind === "audio"
          ? { ...none, path, media: { kind, url: `data:${mimeType};base64,${base64}` } }
          : { ...none, path, binary: true };
      }
      try {
        const file = await engineCall<EngineFile>("files", "read", chatId, path);
        return file.truncated
          ? { ...none, path, too_large: true }
          : { ...none, path, text: file.text, revision: file.revision };
      } catch (error) {
        if (error instanceof EngineError && error.reason === "binary_file")
          return { ...none, path, binary: true };
        throw error;
      }
    },
    search: async (text) => {
      const [texts, names] = await Promise.all([
        engineCall<{ matches: FolderMatch[]; truncated: boolean }>("files", "searchText", chatId, {
          query: text,
        }),
        engineCall<{ paths: string[]; truncated: boolean }>("files", "listIgnored", chatId, text),
      ]);
      return {
        matches: texts.matches.filter((each) => !isPrivate(each.path)),
        ignored: names.paths.filter((path) => !isPrivate(path)),
        truncated: texts.truncated || names.truncated,
      };
    },
    save: (path, text, revision) =>
      engineCall<{ revision: string }>("files", "save", chatId, { path, text, revision }),
  };
}
