"use client";

import type * as React from "react";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

/** A part of a screen that the pairing of this browser must allow. `call` is a call that the part makes. */
export function PairedMay({ call, children }: { call: string; children: React.ReactNode }) {
  return usePairedMay(call) ? children : null;
}

/**
 * Settings that the pairing of this browser may only show: their controls are off without the permission for `call`.
 *
 * A menu opens on the press of the pointer, which a `fieldset` does not stop, so the class stops it.
 */
export function PairedFields({ call, children }: { call: string; children: React.ReactNode }) {
  if (usePairedMay(call)) return children;
  return (
    <fieldset disabled className="contents [&_:disabled]:pointer-events-none">
      {children}
    </fieldset>
  );
}
