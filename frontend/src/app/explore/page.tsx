"use client";

import { Suspense } from "react";
import { ExploreSkeleton, ExploreView } from "@/features/explore";

export default function ExplorePage() {
  return (
    <Suspense fallback={<ExploreSkeleton />}>
      <ExploreView />
    </Suspense>
  );
}
