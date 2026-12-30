"use client";

import * as React from "react";

import { localFolderTree } from "@/shared/lib/api";

/**
 * The files and folders of a local chat's folder for the "@" menu. The backend applies .gitignore,
 * caps the list and reads only a folder that the user picked. Each `refresh` reads it again, and the
 * last list stays until the new one is here.
 */
export function useFolderFiles(folder: string | null) {
  const [listed, setListed] = React.useState<{ folder: string; paths: readonly string[] } | null>(null);
  const reading = React.useRef<string | null>(null);
  const refresh = React.useCallback(() => {
    if (!folder || reading.current === folder) return;
    reading.current = folder;
    const done = (paths: readonly string[] | null) => {
      if (reading.current !== folder) return;
      reading.current = null;
      setListed((last) => {
        if (paths) return { folder, paths };
        return last?.folder === folder ? last : { folder, paths: [] };
      });
    };
    localFolderTree(folder).then(
      ({ entries }) =>
        done(entries.map((entry) => (entry.type === "dir" ? `${entry.path}/` : entry.path))),
      () => done(null),
    );
  }, [folder]);
  return React.useMemo(
    () => folder ? { paths: listed?.folder === folder ? listed.paths : null, refresh } : undefined,
    [folder, listed, refresh],
  );
}
