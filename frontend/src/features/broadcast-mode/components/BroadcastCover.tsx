"use client";

import { isLocalMode } from "@/shared/lib/runtime-env";

import { useBroadcastCover } from "../hooks/use-broadcast-mode";

/** Covers the private details in the app's main window while broadcast mode is on. */
export function BroadcastCover() {
  useBroadcastCover(typeof document !== "undefined" && isLocalMode() ? document : null);
  return null;
}
