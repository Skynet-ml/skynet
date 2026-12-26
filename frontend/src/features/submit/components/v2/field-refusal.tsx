"use client";

import { createContext, useContext, useEffect } from "react";

import { shakeField } from "@/shared/ui/field-error";

/** The field that held the last press of Continue; each press makes a new object. */
export interface FieldRefusal {
  field: "objective" | "budget";
  /** The screen the press was on; another screen drops the refusal. */
  screen: string;
}

export const FieldRefusalContext = createContext<FieldRefusal | null>(null);

/**
 * Whether Continue was refused because of `field`. Each refusal moves the
 * focus to the input with `inputId` and shakes it.
 */
export function useFieldRefusal(field: FieldRefusal["field"], inputId: string): boolean {
  const refusal = useContext(FieldRefusalContext);
  const mine = refusal?.field === field ? refusal : null;
  useEffect(() => {
    if (!mine) return;
    const input = document.getElementById(inputId);
    input?.focus();
    shakeField(input);
  }, [mine, inputId]);
  return mine !== null;
}
