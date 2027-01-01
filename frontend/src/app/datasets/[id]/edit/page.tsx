"use client";

import { Suspense } from "react";
import { DatasetEditorSkeleton, DatasetEditorView } from "@/features/datasets";

export default function DatasetEditPage() {
  return (
    <Suspense fallback={<DatasetEditorSkeleton />}>
      <DatasetEditorView />
    </Suspense>
  );
}
