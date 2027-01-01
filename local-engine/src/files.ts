/** The files of the chat's folder: list, find, search in the text, read, and save an edit. */
import { chatFolder } from "./chat-folder.ts";
import type { Context } from "./context.ts";
import { browseFolders } from "./folder-browse.ts";
import {
  WORKSPACE_BASENAME_LOOKUP_LIMIT,
  WS_METHODS,
  fileContentRevision,
  needsWorkspaceBasenameLookup,
  pickCaseInsensitiveLinkMatch,
  pickProjectLinkMatch,
  pickWorkspaceLinkMatch,
  resolveWorkspaceFilePath,
  workspaceLinkLookupQuery,
} from "./t3.ts";
import { LocalChatError, type FilesApi } from "./types.ts";

export function createFiles(context: Context): FilesApi {
  const { connection, shell } = context;
  const list = (entries: ReadonlyArray<{ readonly path: string; readonly kind: "file" | "directory"; readonly ignored?: boolean | undefined }>) =>
    entries.map(({ path, kind, ignored }) => ({ path, kind, ...(ignored ? { ignored } : {}) }));
  /** False only when T3 says that nothing is there. A failed check is no reason to look for another file. */
  async function canExist(path: string): Promise<boolean> {
    try {
      return (await connection.call(WS_METHODS.filesystemGetMetadata, { paths: [path] })).entries[0] !== null;
    } catch {
      return true;
    }
  }
  async function searchRoot(root: string, path: string) {
    const query = workspaceLinkLookupQuery(path, root);
    if (query === null) return { root, entries: [] };
    const found = await connection
      .call(WS_METHODS.projectsSearchEntries, { cwd: root, query, limit: WORKSPACE_BASENAME_LOOKUP_LIMIT, kind: "file" })
      .catch(() => ({ entries: [] }));
    return { root, entries: found.entries };
  }
  return {
    browse: (path) => browseFolders(connection, path),

    async locate(chatId, path) {
      const folder = await chatFolder(context, chatId);
      const exact = path.replace(/^(?:\.[\\/]+)+/, "");
      if (workspaceLinkLookupQuery(exact, folder) === null) return null;
      // A search can be cut or not ready, so a path with a folder opens as written whenever it exists.
      const nameOnly = needsWorkspaceBasenameLookup(path);
      if (!nameOnly && (await canExist(resolveWorkspaceFilePath(exact, folder)))) return null;
      const own = await searchRoot(folder, path);
      const match = pickWorkspaceLinkMatch(path, folder, own.entries);
      if (match !== null) return { folder, path: match };
      // A file of another project never replaces a file of this chat that the search missed.
      if (nameOnly && (await canExist(resolveWorkspaceFilePath(path, folder)))) return null;
      const project = shell.folderPath(shell.thread(chatId).projectId);
      const roots = shell.folders().map((one) => one.path).filter((root) => root !== folder && root !== project);
      const others = await Promise.all(roots.map((root) => searchRoot(root, path)));
      const full = pickProjectLinkMatch(path, [own, ...others]) ?? pickCaseInsensitiveLinkMatch(path, own, others);
      if (full === null) return null;
      for (const { root, entries } of [own, ...others]) {
        const entry = entries.find((one) => one.path === full || resolveWorkspaceFilePath(one.path, root) === full);
        if (entry) return { folder: root, path: entry.path };
      }
      return null;
    },

    async list(chatId, directory) {
      const { entries, truncated } = await connection.call(WS_METHODS.projectsListEntries, {
        cwd: await chatFolder(context, chatId),
        ...(directory === undefined ? {} : { directoryPath: directory }),
      });
      return { entries: list(entries), truncated };
    },

    async find(chatId, query) {
      const { entries, truncated } = await connection.call(WS_METHODS.projectsSearchEntries, { cwd: await chatFolder(context, chatId), query, limit: 50 });
      return { entries: list(entries), truncated };
    },

    async listIgnored(chatId, query) {
      const { files, truncated } = await connection.call(WS_METHODS.projectsListIgnoredFiles, { cwd: await chatFolder(context, chatId), query });
      return { paths: files.map((file) => file.path), truncated };
    },

    async searchText(chatId, { query, caseSensitive, wholeWord, regex }) {
      const { matches, truncated, regexFallbackError } = await connection.call(WS_METHODS.projectsSearchContents, {
        cwd: await chatFolder(context, chatId),
        query,
        limit: 200,
        caseSensitive: caseSensitive === true,
        wholeWord: wholeWord === true,
        useRegex: regex === true,
      });
      return {
        matches: matches.map(({ path, lineNumber, lineContent, matchRanges }) => ({
          path,
          line: lineNumber,
          text: lineContent,
          ranges: matchRanges.map(({ start, end }) => ({ start, end })),
        })),
        truncated,
        regexError: regexFallbackError ?? null,
      };
    },

    async read(chatId, path) {
      const { contents, byteLength, truncated, readOnly } = await connection.call(WS_METHODS.projectsReadFile, {
        cwd: await chatFolder(context, chatId),
        relativePath: path,
      }).catch((error: unknown) => {
        // T3's message is the same for each failed read, so the reason tells a file without text from a real failure.
        if (error instanceof LocalChatError && (error.cause as { failure?: string } | undefined)?.failure === "binary_file")
          throw new LocalChatError(error.code, `${path} is binary.`, { cause: error.cause, reason: "binary_file", ...(error.t3Tag ? { t3Tag: error.t3Tag } : {}) });
        throw error;
      });
      return { text: contents, size: byteLength, truncated, revision: truncated || readOnly ? null : fileContentRevision(contents) };
    },

    async save(chatId, { path, text, revision }) {
      await connection.call(WS_METHODS.projectsWriteFile, {
        cwd: await chatFolder(context, chatId),
        relativePath: path,
        contents: text,
        // T3 refuses when the CLI or the user changed the file after the read.
        ifRevisions: [revision],
      });
      return { revision: fileContentRevision(text) };
    },
  };
}
