import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { IssuePage, IssueQuery } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { onIssue } from "../lib/changes";
import { START_WAIT_MS, engineIsOff, engineStarts } from "../lib/engine-errors";
import type { IssueFilters, IssueSummary, Load } from "../types";

const SEARCH_WAIT_MS = 300;

interface Answer {
  /** The filters that it answers. */
  key: string;
  load: Load | "off";
  issues: readonly IssueSummary[];
  cursors: IssuePage["cursors"];
  partial: boolean;
}

const none = (key: string, load: Answer["load"]): Answer => ({
  key,
  load,
  issues: [],
  cursors: null,
  partial: false,
});

const queryOf = ({ repository, query, ...rest }: IssueFilters): IssueQuery => ({
  ...rest,
  ...(repository && { repository }),
  ...(query && { query }),
});

/** The issues that the trackers give for these filters, page by page. */
export function useIssueList(filters: IssueFilters) {
  const [query, setQuery] = React.useState(filters.query.trim());
  const typed = filters.query.trim();
  React.useEffect(() => {
    const timer = setTimeout(() => setQuery(typed), typed ? SEARCH_WAIT_MS : 0);
    return () => clearTimeout(timer);
  }, [typed]);

  const key = JSON.stringify({ ...filters, query });
  const [answer, setAnswer] = React.useState<Answer>(() => none(key, "loading"));
  const [places, setPlaces] = React.useState<IssuePage["places"]>([]);
  const turn = React.useRef(0);
  const busy = React.useRef(false);

  const read = React.useCallback(
    (refresh: boolean) => {
      const now = ++turn.current;
      const asked = JSON.parse(key) as IssueFilters;
      busy.current = false;
      ask();
      function ask() {
        void engineCall<IssuePage>("issues", "list", {
          ...queryOf(asked),
          ...(refresh && { refresh }),
        })
          .then((page) => {
            if (now !== turn.current) return;
            // A page of one place does not give the other places.
            if (!asked.repository) setPlaces(page.places);
            const { issues, cursors } = page;
            setAnswer(
              !issues.length && page.failed > 0
                ? none(key, "failed")
                : { key, load: "ready", issues, cursors, partial: page.failed > 0 },
            );
          })
          .catch((error: unknown) => {
            if (now !== turn.current) return;
            if (engineStarts(error))
              setTimeout(() => now === turn.current && ask(), START_WAIT_MS);
            else setAnswer(none(key, engineIsOff(error) ? "off" : "failed"));
          });
      }
    },
    [key],
  );

  React.useEffect(() => {
    read(false);
    return () => void turn.current++;
  }, [read]);

  React.useEffect(
    () =>
      onIssue((issue) =>
        setAnswer((last) =>
          last.issues.some(({ id }) => id === issue.id)
            ? { ...last, issues: last.issues.map((row) => (row.id === issue.id ? issue : row)) }
            : last,
        ),
      ),
    [],
  );

  const more = () => {
    if (busy.current || !answer.cursors) return;
    const now = turn.current;
    busy.current = true;
    void engineCall<IssuePage>("issues", "list", {
      ...queryOf(JSON.parse(key) as IssueFilters),
      cursors: answer.cursors,
    })
      .then((page) => {
        if (now !== turn.current) return;
        // An issue that changed between two pages comes twice.
        const fresh = new Set(page.issues.map(({ id }) => id));
        setAnswer((last) => ({
          ...last,
          issues: [...last.issues.filter(({ id }) => !fresh.has(id)), ...page.issues],
          cursors: page.cursors,
          partial: last.partial || page.failed > 0,
        }));
      })
      .catch(() => now === turn.current && toast.error(msg("issues.more_failed")))
      .finally(() => {
        if (now === turn.current) busy.current = false;
      });
  };

  const waits = answer.key !== key || typed !== query;
  return {
    issues: waits ? [] : answer.issues,
    load: waits ? ("loading" as const) : answer.load,
    partial: !waits && answer.partial,
    places,
    more: !waits && answer.cursors ? more : undefined,
    /** Shows the bones again. */
    retry: () => {
      setAnswer(none(key, "loading"));
      read(true);
    },
    /** Keeps the rows until the answer comes. */
    refresh: () => read(true),
  };
}
