import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { PullReviewsApi } from "@/features/local-engine/types";

type Options = Awaited<ReturnType<PullReviewsApi["filterOptions"]>>;
const TYPING_MS = 250;

/** The labels and authors that the hosts know. It asks when the menu opens and after typing. */
export function useHostFilters(open: boolean, query: string) {
  const [labels, setLabels] = React.useState<Options["labels"]>([]);
  const [authors, setAuthors] = React.useState<Options["authors"]>([]);
  const [state, setState] = React.useState<"loading" | "failed" | "ready">("loading");
  const wanted = query.trim();

  React.useEffect(() => {
    if (!open) return;
    let current = true;
    engineCall<Options>("pullReviews", "filterOptions", { kind: "labels" }).then(
      (found) => current && setLabels(found.labels),
      // The labels of the listed pull requests stay in the menu.
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [open]);

  React.useEffect(() => {
    if (!open) return;
    let current = true;
    setState("loading");
    const timer = window.setTimeout(
      () => {
        engineCall<Options>("pullReviews", "filterOptions", {
          kind: "authors",
          ...(wanted && { query: wanted }),
        }).then(
          (found) => {
            if (!current) return;
            setAuthors(found.authors);
            setState("ready");
          },
          () => current && setState("failed"),
        );
      },
      wanted ? TYPING_MS : 0,
    );
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [open, wanted]);

  return { labels, authors, state };
}
