"use client";

import * as React from "react";
import type { ProjectRulesState } from "@/features/local-engine/types";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import { PROJECT_RULES_CHANGED_EVENT, readProjectRules } from "../lib/project-rules";

const RETRY_MS = 2_000;

/**
 * The rules of the project in `folder`; null without a folder, and when the engine is off.
 * `pending` until the first answer for this folder. Without an answer it asks again.
 */
export function useProjectRules(folder: string | null): { state: ProjectRulesState | null; pending: boolean } {
  const [read, setRead] = React.useState<{ folder: string; state: ProjectRulesState | null } | null>(null);
  const asks = folder !== null && isLocalMode();
  React.useEffect(() => {
    if (!asks) return;
    let last = 0;
    let again: ReturnType<typeof setTimeout> | undefined;
    const load = () => {
      const turn = ++last;
      clearTimeout(again);
      readProjectRules(folder).then(
        (state) => {
          // An engine that stops must not free the rules that count.
          if (turn === last) setRead((now) => (state === null && now?.folder === folder ? now : { folder, state }));
        },
        () => {
          if (turn === last) again = setTimeout(load, RETRY_MS);
        },
      );
    };
    load();
    const events = [PROJECT_RULES_CHANGED_EVENT, PROVIDERS_CHANGED_EVENT];
    for (const event of events) window.addEventListener(event, load);
    return () => {
      last = -1;
      clearTimeout(again);
      for (const event of events) window.removeEventListener(event, load);
    };
  }, [asks, folder]);
  const known = asks && read?.folder === folder;
  return { state: known ? read.state : null, pending: asks && !known };
}
