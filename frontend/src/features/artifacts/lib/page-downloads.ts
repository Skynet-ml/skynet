import * as React from "react";

import type { BrowserPage, BrowserPageEvent } from "@/features/local-engine/types";

type Download = Extract<BrowserPageEvent, { type: "download" }> & { pageId: string };

const NONE: readonly Download[] = [];
/** By chat. The engine tells of a download one time, so a view that starts again must not lose it. */
const offered = new Map<string, readonly Download[]>();
const readers = new Set<() => void>();

function change(chatId: string, next: (old: readonly Download[]) => readonly Download[]): void {
  const old = offered.get(chatId) ?? NONE;
  const now = next(old);
  if (now.length === old.length && now.every((each, index) => each === old[index])) return;
  if (now.length) offered.set(chatId, now);
  else offered.delete(chatId);
  for (const read of readers) read();
}

export const addDownload = (chatId: string, download: Download) =>
  change(chatId, (old) => [...old.filter((each) => each.id !== download.id), download]);

export const dropDownload = (chatId: string, id: string) =>
  change(chatId, (old) => old.filter((each) => each.id !== id));

/** The engine deletes the files of a page with the page. */
export const keepDownloadsOf = (chatId: string, pages: readonly BrowserPage[]) =>
  change(chatId, (old) => old.filter(({ pageId }) => pages.some((page) => page.id === pageId)));

function subscribe(read: () => void): () => void {
  readers.add(read);
  return () => void readers.delete(read);
}

/** The downloads of a chat's pages that the user did not save or dismiss yet. */
export const useDownloads = (chatId: string) =>
  React.useSyncExternalStore(
    subscribe,
    () => offered.get(chatId) ?? NONE,
    () => NONE,
  );
