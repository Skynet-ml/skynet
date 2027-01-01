"use client";

import * as React from "react";

import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { isLocalMode } from "@/shared/lib/runtime-env";

import { coverPrivateText } from "../lib/cover-private-text";

const never = () => () => {};

/**
 * Whether private details are covered. The server render does not know the choice, so until the
 * page read it the answer is yes: a detail that shows for one frame is already in the recording.
 */
export function useBroadcastOn(): boolean {
  const { coverPrivate } = useDevicePrefs();
  const loaded = React.useSyncExternalStore(
    never,
    () => true,
    () => false,
  );
  return !loaded || (isLocalMode() && coverPrivate);
}

/** Names a guest page after the shared chat. A covered page keeps the plain title, which every window list shows. */
export function useGuestTitle(chatName: string | null): void {
  const shown = useBroadcastOn() ? null : chatName;
  React.useEffect(() => {
    if (!shown) return;
    const base = document.title;
    document.title = shown;
    return () => {
      // A page that opened in the meantime has its own title.
      if (document.title === shown) document.title = base;
    };
  }, [shown]);
}

/** Covers the private details in one window. A popped-out window calls it with its own document. */
export function useBroadcastCover(doc: Document | null | undefined): void {
  const on = useBroadcastOn();
  React.useLayoutEffect(() => {
    if (on && doc) return coverPrivateText(doc);
  }, [on, doc]);
}
