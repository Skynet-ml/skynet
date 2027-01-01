"use client";

import type * as React from "react";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

/** A part of a screen that the pairing of this browser must allow. `call` is a call that the part makes. */
export function PairedMay({ call, children }: { call: string; children: React.ReactNode }) {
  return usePairedMay(call) ? children : null;
}
