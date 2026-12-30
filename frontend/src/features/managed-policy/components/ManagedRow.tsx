"use client";

import type { ReactNode } from "react";

import { useManagedPolicy } from "../hooks/use-managed-policy";
import { ManagedSetting } from "./ManagedSetting";

/** A settings row that the organization's policy can lock. `paths` are the engine's names of its settings. */
export function ManagedRow({ paths, children }: { paths: string[]; children: ReactNode }) {
  return <ManagedSetting policy={useManagedPolicy(...paths)}>{children}</ManagedSetting>;
}
