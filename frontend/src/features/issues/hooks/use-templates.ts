import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { IssueTemplates } from "@/features/local-engine/types";

/** The issue templates of a repository. The old answer never shows for a new repository. */
export function useTemplates(repository: string) {
  const [answer, setAnswer] = React.useState<{ of: string; templates: IssueTemplates | null }>();
  const [turn, setTurn] = React.useState(0);
  React.useEffect(() => {
    if (!repository) return;
    let live = true;
    const show = (templates: IssueTemplates | null) =>
      live && setAnswer({ of: repository, templates });
    engineCall<IssueTemplates>("issues", "templates", repository).then(show, () => show(null));
    return () => {
      live = false;
    };
  }, [repository, turn]);
  const now = answer?.of === repository ? answer : undefined;
  return {
    templates: now?.templates ?? null,
    failed: now?.templates === null,
    retry: () => {
      setAnswer(undefined);
      setTurn((last) => last + 1);
    },
  };
}
