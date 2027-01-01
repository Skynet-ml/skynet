"use client";

import { Suspense } from "react";
import { SubmitEntry, SubmitLoading } from "@/features/submit";

export default function SubmitPage() {
  return (
    <Suspense fallback={<SubmitLoading />}>
      <SubmitEntry />
    </Suspense>
  );
}
