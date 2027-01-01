"use client";

import { Suspense } from "react";
import { DatasetsSkeleton, DatasetsView } from "@/features/datasets";

export default function DatasetsPage() {
  return (
    <Suspense
      fallback={
        <div className="pb-16">
          <DatasetsSkeleton />
        </div>
      }
    >
      <DatasetsView />
    </Suspense>
  );
}
