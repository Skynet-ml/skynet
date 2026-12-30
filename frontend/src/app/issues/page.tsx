"use client";

import { notFound } from "next/navigation";
import { useSyncExternalStore } from "react";
import { IssuesPage } from "@/features/issues";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";

const noSubscribe = () => () => {};

export default function IssuesRoute() {
  const { web } = useResourceMode();
  // The server cannot see the Local/Web pick, so the Mac app decides after hydration.
  const hydrated = useSyncExternalStore(
    noSubscribe,
    () => true,
    () => false,
  );
  // The issues belong to the projects on this Mac.
  if (!isLocalMode() || (hydrated && web)) notFound();
  return hydrated ? <IssuesPage /> : null;
}
