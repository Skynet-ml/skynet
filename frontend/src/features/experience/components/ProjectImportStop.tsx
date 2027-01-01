"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { linkedProblemText } from "@/features/computer-links/linked-chats";
import { EngineError, useEngineRead } from "@/features/local-engine";
import { useWait } from "@/shared/hooks/use-wait";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { EmptyState } from "@/shared/ui/empty-state";
import { Folder } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { CheckboxIndicator } from "@/shared/ui/select-checkbox";
import { BusyLabel } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";

import {
  importProject,
  projectClis,
  scanProjects,
  splitProjectPath,
  startsPicked,
} from "../lib/project-import";

// The chat list reads itself again on this event; use-conversation-store.ts listens for it.
const CONVERSATIONS_CHANGED_EVENT = "skynet:conversations-changed";
const ROW_CLASS = "flex items-center gap-3 px-2 py-2";

/**
 * The setup's import of projects: the folders where the user's CLIs already have chats. Recent
 * repositories start ticked. The user can leave the stop at any time; an import that runs goes on.
 * With `environmentId` the folders, the CLIs and the new chats are those of that linked computer.
 */
export function ProjectImportStop({ environmentId }: { environmentId?: string }) {
  const linked = environmentId !== undefined;
  // Why the linked computer did not answer.
  const [problem, setProblem] = React.useState<string | null>(null);
  const scan = React.useCallback(async () => {
    try {
      const found = await scanProjects(environmentId);
      setProblem(null);
      return found;
    } catch (error) {
      if (environmentId !== undefined) setProblem(linkedProblemText(error));
      throw error;
    }
  }, [environmentId]);
  const { data: projects, failed, reload } = useEngineRead(scan);
  // Null until the user changes a tick.
  const [picks, setPicks] = React.useState<ReadonlySet<string> | null>(null);
  const [importing, setImporting] = React.useState(false);
  const [missed, setMissed] = React.useState<readonly string[]>([]);
  const loading = projects === null && !failed;
  const wait = useWait({ key: linked ? "linked-import-scan" : "project-import-scan", active: loading, failed: failed && !projects });

  const picked = (projects ?? []).filter((project) =>
    picks ? picks.has(project.id) : startsPicked(project),
  );
  const toggle = (id: string) => {
    const next = new Set(picked.map((project) => project.id));
    if (!next.delete(id)) next.add(id);
    setPicks(next);
  };

  const submit = async () => {
    setImporting(true);
    setMissed([]);
    let chats = 0;
    const left: typeof picked = [];
    let down = false;
    for (const project of picked) {
      const added = down
        ? 0
        : await importProject(project.id, environmentId).catch((error: unknown) => {
            // A linked computer that is away fails for every folder, so the rest does not wait for it.
            down = linked && !(error instanceof EngineError && error.code === "invalid_input");
            return 0;
          });
      if (added === 0) left.push(project);
      else if (!linked) window.dispatchEvent(new window.CustomEvent(CONVERSATIONS_CHANGED_EVENT));
      chats += added;
    }
    if (chats > 0) toast.success(formatMsg("agent.session_import.done", { count: chats }));
    setMissed(left.map((project) => splitProjectPath(project.folder).name));
    await reload(true);
    setPicks(new Set(left.map((project) => project.id)));
    setImporting(false);
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="relative max-h-64 overflow-y-auto overscroll-contain edge-fade-y">
        <WaitProgress wait={wait} label={msg("experience.setup.projects.loading")} floating />
        {loading && (
          <RowsSkeleton
            rows={3}
            label={msg("experience.setup.projects.loading")}
            rowClassName={ROW_CLASS}
            icon={20}
            meta
          />
        )}
        {failed && !projects && (
          <EmptyState
            icon={Folder}
            variant="compact"
            title={problem ?? msg("experience.setup.projects.load_failed")}
            action={{ label: msg("connectors.retry"), onClick: () => void reload(true) }}
          />
        )}
        {projects?.length === 0 && (
          <EmptyState
            icon={Folder}
            variant="compact"
            title={msg("experience.setup.projects.empty")}
          />
        )}
        {projects?.map((project) => {
          const { name, parent } = splitProjectPath(project.folder);
          const checked = picked.includes(project);
          return (
            <label
              key={project.id}
              className={`${ROW_CLASS} group cursor-pointer hover:bg-accent/60`}
            >
              <input
                type="checkbox"
                className="peer sr-only"
                checked={checked}
                disabled={importing}
                onChange={() => toggle(project.id)}
              />
              <CheckboxIndicator checked={checked} />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm" dir="auto">
                  {name}
                </span>
                <span className="block truncate text-xs text-muted-foreground">
                  {formatMsg("experience.setup.projects.chats", { count: project.chats })}
                  {project.updatedAt && ` · ${formatRelativeTime(project.updatedAt)}`}
                  {parent && " · "}
                  <bdi dir="ltr">{parent}</bdi>
                </span>
              </span>
              <span className="flex shrink-0 gap-1">
                {projectClis(project.driver).map((cli) => (
                  <ProviderLogo key={cli} slug={cli} size={16} />
                ))}
              </span>
            </label>
          );
        })}
      </div>
      {problem && projects && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
      {missed.length > 0 && (
        <p role="alert" className="text-sm text-destructive">
          {formatMsg("experience.setup.projects.missed", { names: missed.join(", ") })}
        </p>
      )}
      {!!projects?.length && (
        <Button
          className="self-start"
          disabled={picked.length === 0 || importing}
          onClick={() => void submit()}
        >
          <BusyLabel busy={importing} name="project-import">
            {formatMsg("experience.setup.projects.submit", { count: picked.length })}
          </BusyLabel>
        </Button>
      )}
    </div>
  );
}
