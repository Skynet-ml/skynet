"use client";

import Link from "next/link";
import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { WorkflowsApi } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { toRun } from "../lib/engine";
import { StateMark } from "./parts";

type About = Awaited<ReturnType<WorkflowsApi["about"]>>;

/** The workflow runs about an issue or a pull request, on its own page. Nothing shows without a run. */
export function RunsAbout({
  url,
  issue,
  className,
}: {
  url: string;
  /** The id of the issue. */
  issue?: string;
  className?: string;
}) {
  const [answer, setAnswer] = React.useState<{ url: string; about: About } | null>(null);
  React.useEffect(() => {
    let live = true;
    void engineCall<About>("workflows", "about", url, ...(issue ? [issue] : [])).then(
      (about) => live && setAnswer({ url, about }),
      () => {}, // Workflows are off, or the engine does not answer. The page itself says so.
    );
    return () => {
      live = false;
    };
  }, [url, issue]);

  const about = answer?.url === url ? answer.about : null;
  if (!about?.runs.length) return null;
  return (
    <section aria-label={msg("workflows.runs_about")} className={cn("flex flex-col gap-1", className)}>
      <h3 className="text-sm! font-medium!">{msg("workflows.runs_about")}</h3>
      <ul>
        {about.runs.map((info) => {
          const question = about.questions.find(({ runId }) => runId === info.id);
          const run = toRun(info, question !== undefined);
          const state = question && run.status === "waiting" ? "asks" : run.status;
          return (
            <li key={run.id}>
              <Link
                href={`/workflows?run=${encodeURIComponent(run.id)}`}
                className="flex min-h-8 min-w-0 items-center gap-2 text-sm underline-offset-4 hover:underline max-lg:min-h-11"
              >
                <StateMark state={state} label={msg(`workflows.state_${state}`)} />
                <bdi className="min-w-0 flex-1 truncate">{run.title}</bdi>
                {question && (
                  <bdi className="max-w-1/3 truncate text-xs text-muted-foreground">{question.title}</bdi>
                )}
                <bdi className="max-w-1/3 truncate text-xs text-muted-foreground">{run.workflow}</bdi>
              </Link>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
