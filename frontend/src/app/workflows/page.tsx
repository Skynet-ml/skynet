"use client";

import { notFound } from "next/navigation";
import { useSyncExternalStore } from "react";
import { WorkflowsPage } from "@/features/workflows";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";

const noSubscribe = () => () => {};

export default function WorkflowsRoute() {
  const { web } = useResourceMode();
  // The server cannot see the Local/Web pick, so the Mac app decides after hydration.
  const hydrated = useSyncExternalStore(
    noSubscribe,
    () => true,
    () => false,
  );
  // The workflows run on this Mac.
  if (!isLocalMode() || (hydrated && web)) notFound();
  return hydrated ? <WorkflowsPage /> : null;
}
