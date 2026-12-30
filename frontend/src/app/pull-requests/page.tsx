"use client";

import { notFound } from "next/navigation";
import { useSyncExternalStore } from "react";
import { PullRequestsPage } from "@/features/pull-requests";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";

const noSubscribe = () => () => {};

export default function PullRequestsRoute() {
  const { web } = useResourceMode();
  // The server cannot see the Local/Web pick, so the Mac app decides after hydration.
  const hydrated = useSyncExternalStore(
    noSubscribe,
    () => true,
    () => false,
  );
  // The pull requests belong to the projects on this Mac.
  if (!isLocalMode() || (hydrated && web)) notFound();
  return hydrated ? <PullRequestsPage /> : null;
}
