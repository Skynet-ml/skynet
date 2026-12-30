import * as React from "react";

import type { GuideProgress } from "../types";

const START: GuideProgress = { at: 0, read: [] };
const keyOf = (url: string) => `skynet.review-guide-progress.${url}`;

function saved(url: string, writtenAt: string): GuideProgress {
  try {
    const value = JSON.parse(localStorage.getItem(keyOf(url)) ?? "null") as
      | (GuideProgress & { writtenAt: string })
      | null;
    if (value?.writtenAt === writtenAt && Array.isArray(value.read) && Number.isInteger(value.at))
      return { at: value.at, read: value.read };
  } catch {
    // A blocked storage or a broken text: start at the first stop.
  }
  return START;
}

/** Where the user is in the guide. A guide that is written again starts at its first stop. */
export function useGuideProgress(url: string, writtenAt: string) {
  const [current, setCurrent] = React.useState({ writtenAt, value: saved(url, writtenAt) });
  if (current.writtenAt !== writtenAt)
    setCurrent({ writtenAt, value: saved(url, writtenAt) });
  const onProgress = (value: GuideProgress) => {
    setCurrent({ writtenAt, value });
    try {
      localStorage.setItem(keyOf(url), JSON.stringify({ ...value, writtenAt }));
    } catch {
      // The place stays until the tab closes.
    }
  };
  return [current.value, onProgress] as const;
}
