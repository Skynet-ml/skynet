"use client";

import * as React from "react";

import { effortLabel } from "@/shared/lib/model-efforts";
import { modelDisplayName, modelLogoSlug } from "@/shared/lib/model-provider";
import { ProviderLogo } from "@/shared/ui/provider-logo";

export interface SubagentModel {
  modelId: string | null;
  effort: string | null;
  /** The name the composer's model chip shows for `modelId`; without it, the id names itself. */
  name?: string;
}

/**
 * The chat's model and effort, for a subagent row that names neither. Only the
 * chat panel provides it, so a row of another session shows no fallback.
 */
export const SubagentDefaultsContext = React.createContext<SubagentModel | undefined>(undefined);

/**
 * The model and effort that a subagent call names, from its arguments. The
 * Claude CLI names its model by alias ("sonnet"); Pi names a catalog id.
 */
export function subagentModel(args: Record<string, unknown>): SubagentModel {
  const text = (value: unknown) => (typeof value === "string" && value.trim() ? value.trim() : null);
  return { modelId: text(args.model), effort: text(args.effort) ?? text(args.reasoning_effort) };
}

/** A bare CLI alias ("sonnet") reads as its family name ("Sonnet"); a full id keeps its display name. */
function displayName(id: string): string {
  return /^[a-z]+$/.test(id) ? id.charAt(0).toUpperCase() + id.slice(1) : modelDisplayName(id);
}

/** Whether a subagent shows a model chip: its call or the chat names a model or an effort. */
export function hasSubagentModel(model: SubagentModel, fallback?: SubagentModel): boolean {
  return Boolean(model.modelId ?? model.effort ?? fallback?.modelId ?? fallback?.effort);
}

/**
 * The subagent's model as the composer shows it: the lab's logo, the name and
 * the effort. A call that names no model or effort runs at the chat's, `fallback`.
 */
export function SubagentModelChip({ model, fallback }: { model: SubagentModel; fallback?: SubagentModel }) {
  const modelId = model.modelId ?? fallback?.modelId ?? null;
  const effort = model.effort ?? fallback?.effort ?? null;
  if (!modelId && !effort) return null;
  const name = model.modelId ? displayName(model.modelId) : (fallback?.name ?? (modelId && displayName(modelId)));
  // As in the composer's model picker: the name in medium weight, the effort a lighter suffix.
  return (
    <span data-model className="inline-flex min-w-0 items-center gap-1">
      {modelId && <ProviderLogo slug={modelLogoSlug(modelId)} size={12} />}
      {modelId && (
        <span className="truncate font-medium text-foreground/80" dir="ltr">
          {name}
        </span>
      )}
      {effort && <span className="shrink-0 font-normal text-muted-foreground">{effortLabel(effort)}</span>}
    </span>
  );
}
