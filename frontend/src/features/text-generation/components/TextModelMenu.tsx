"use client";

import * as React from "react";

import type { ModelChoice } from "@/features/local-engine/types";
import { ComposerModelMenu } from "@/shared/ui/agent";
import { Bone } from "@/shared/ui/skeleton";
import type { TextModelsState } from "../hooks/use-text-models";
import { textMenu, type TextMenu } from "../lib/text-models";

/** A model menu for one kind of text. It shows `follows` while the user made no choice. */
export function TextModelMenu({
  source: { state, models, retry },
  choice,
  follows,
  agentsOnly = false,
  readersOnly = false,
  onChange,
}: {
  source: TextModelsState;
  choice: ModelChoice | null;
  follows: ModelChoice | null;
  /** Without the user's model APIs, for work that needs a coding agent. */
  agentsOnly?: boolean;
  /** Only the coding agents that can look through a folder before they write. */
  readersOnly?: boolean;
  onChange: (next: ModelChoice) => void;
}) {
  // The menu changes the model and the effort in one click, so each change starts from the last one.
  const wanted = React.useRef(choice);
  React.useEffect(() => {
    wanted.current = choice;
  }, [choice]);
  if (state === "loading") return <Bone className="h-6 w-40" />;
  const menuOf = (current: ModelChoice | null) =>
    models && textMenu(models, current ?? follows ?? models.common, agentsOnly, readersOnly);
  const menu = menuOf(choice);
  const change = (pick: (from: TextMenu) => ModelChoice | null) => {
    const from = menuOf(wanted.current);
    const next = from && pick(from);
    if (!next || JSON.stringify(next) === JSON.stringify(wanted.current)) return;
    wanted.current = next;
    onChange(next);
  };
  return (
    <ComposerModelMenu
      models={menu?.models ?? []}
      allModels={menu?.models ?? []}
      side="local"
      cliModels={{ state: menu ? "ready" : "failed", onRetry: retry }}
      value={menu?.value ?? null}
      onChange={(value) => change((from) => (value ? from.choose(value, from.effort) : null))}
      effort={menu?.effort ?? null}
      onEffortChange={(effort) => change((from) => (from.value ? from.choose(from.value, effort) : null))}
    />
  );
}
