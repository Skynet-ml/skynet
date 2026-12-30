"use client";

import { notFound } from "next/navigation";
import { Suspense, useSyncExternalStore } from "react";
import { StorageSkeleton, StorageView } from "@/features/storage";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";

const noSubscribe = () => () => {};

export default function StoragePage() {
  const { web } = useResourceMode();
  // The server cannot see the Local/Web pick, so the Mac app decides after hydration.
  const hydrated = useSyncExternalStore(
    noSubscribe,
    () => true,
    () => false,
  );
  if (isLocalMode() && !hydrated) return <StorageSkeleton />;
  // The Mac's own data has no storage budget (SKY-1187).
  if (isLocalMode() && !web) notFound();
  return (
    <Suspense fallback={<StorageSkeleton />}>
      <StorageView />
    </Suspense>
  );
}
