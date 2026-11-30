"use client";

import * as React from "react";

import { getAccountExperience } from "@/shared/lib/api";

let cached: Promise<boolean> | null = null;

function load(): Promise<boolean> {
  // The setting comes with SKY-1046 and is one value for the whole deployment, so one
  // answer serves the page. A server without it, or any failure, reads as off. A failure
  // stays off until the page loads again, so no two views of the page disagree.
  cached ??= getAccountExperience()
    .then((r) => (r as { artifacts_enabled?: unknown }).artifacts_enabled === true)
    .catch(() => false);
  return cached;
}

/** Whether the deployment serves artifacts; false until the server says so. */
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
