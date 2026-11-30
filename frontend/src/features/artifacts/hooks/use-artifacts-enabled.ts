"use client";

import * as React from "react";

import { getAccountExperience } from "@/shared/lib/api";

let cached: Promise<boolean> | null = null;

function load(): Promise<boolean> {
  // The switch comes with SKY-1046; a server without it, or any failure, reads as off.
  cached ??= getAccountExperience()
    .then((r) => (r as { artifacts_enabled?: unknown }).artifacts_enabled === true)
    .catch(() => {
      cached = null;
      return false;
    });
  return cached;
}

/** Whether the account has artifacts on; false until the server says so. */
export function useArtifactsEnabled(): boolean {
  const [enabled, setEnabled] = React.useState(false);
  React.useEffect(() => {
    let live = true;
    void load().then((on) => {
      if (live) setEnabled(on);
    });
    return () => {
      live = false;
    };
  }, []);
  return enabled;
}
