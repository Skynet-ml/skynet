"use client";

import type * as React from "react";
import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";

/** What a paired browser may not do. Each settings row in it is also in `OWNER_ROWS` of `settings/lib/tabs.ts`. */
export function OwnerOnly({ children }: { children: React.ReactNode }) {
  return usePairedBrowser() ? null : children;
}
