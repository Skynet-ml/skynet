"use client";

import { useEffect, useRef } from "react";
import { readDevicePrefs } from "@/shared/lib/device-prefs";
import { notifyUser, requestNotificationPermission, tabInForeground } from "@/shared/lib/os-notifications";

/**
 * Sends an OS notification when `busy` drops back to false. The message is
 * read at that moment, so it can say whether the work succeeded or failed.
 * Permission is requested when the work starts, while the gesture that
 * started it still counts as user activation.
 */
export function useCompletionNotification(busy: boolean, message: () => string): void {
  const wasBusy = useRef(false);
  const messageRef = useRef(message);
  useEffect(() => {
    messageRef.current = message;
  });
  useEffect(() => {
    if (busy === wasBusy.current) return;
    wasBusy.current = busy;
    if (busy) {
      if (readDevicePrefs().notifyChat !== "never") requestNotificationPermission();
    } else notifyUser(messageRef.current());
  }, [busy]);
}

/** A request of a running chat that waits for the user. */
export type WaitingRequest = {
  id: string;
  /** The chat of the request is the one on screen. */
  shown: boolean;
};

/**
 * Sends one OS notification for each new request, but none for a chat that the user looks at. A request that the
 * settings keep silent stays silent, as the end of the work does.
 */
export function useRequestNotification(requests: readonly WaitingRequest[], message: () => string): void {
  const known = useRef(new Set<string>());
  const messageRef = useRef(message);
  useEffect(() => {
    messageRef.current = message;
  });
  useEffect(() => {
    for (const { id, shown } of requests) {
      if (known.current.has(id)) continue;
      known.current.add(id);
      if (!shown || !tabInForeground()) notifyUser(messageRef.current());
    }
  }, [requests]);
}
