"use client";

import { Suspense } from "react";
import { SubmitEntry } from "@/features/submit";
import { LoadingState } from "@/shared/ui/loading-state";

export default function SubmitPage() {
  return (
    <Suspense fallback={<LoadingState fullPage />}>
      <SubmitEntry />
    </Suspense>
  );
}
