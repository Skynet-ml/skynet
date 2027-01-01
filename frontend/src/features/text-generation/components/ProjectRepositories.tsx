"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, EngineError, openFolder, useEngineRead } from "@/features/local-engine";
import type { ProjectRepository } from "@/features/local-engine/types";
import { formatMsg, msg } from "@/shared/lib/messages";
import { GitFork } from "@/shared/ui/icons";
import { PathPickerButton } from "@/shared/ui/path-picker-button";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { LoadFailed } from "./LoadFailed";

type NamedFolder = Pick<ProjectRepository, "name" | "path">;

interface Read {
  tracked: readonly ProjectRepository[];
  suggested: readonly NamedFolder[];
}

function RepositoryRow({
  name,
  path,
  note,
  children,
}: NamedFolder & { note?: string; children?: React.ReactNode }) {
  return (
    <li className="flex items-center gap-2 py-1.5 ps-7">
      <span className="min-w-0 flex-1 text-sm">
        <bdi className="block truncate text-start">{name}</bdi>
        <bdi dir="ltr" className="block truncate text-start text-xs text-muted-foreground">
          {path}
        </bdi>
      </span>
      {note && <span className="shrink-0 text-xs text-muted-foreground">{note}</span>}
      {children}
    </li>
  );
}

function note({ state, hasCommits, found }: ProjectRepository): string | undefined {
  if (state === "missing") return msg("project_repositories.missing");
  if (state === "plain") return msg("project_repositories.plain");
  if (!hasCommits) return msg("project_repositories.no_commits");
  return found ? msg("project_repositories.found") : undefined;
}

/** The repositories that a project has beside its own folder. A chat in a new worktree can get them too. */
export function ProjectRepositories({ folder }: { folder: string }) {
  const read = React.useCallback(async (): Promise<Read> => {
    const [tracked, suggested] = await Promise.all([
      engineCall<readonly ProjectRepository[]>("projects", "repositories", folder),
      engineCall<readonly NamedFolder[]>("projects", "suggestedRepositories", folder),
    ]);
    return { tracked, suggested };
  }, [folder]);
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [busy, setBusy] = React.useState(false);
  const may = usePairedMay("POST /local/engine/v1/projects/addRepository");
  if (!shown) return null;
  if (failed && !data) return <LoadFailed busy={refreshing} onRetry={() => void reload()} />;
  const save = async (method: "addRepository" | "removeRepository", path: string) => {
    setBusy(true);
    try {
      await engineCall("projects", method, folder, path);
      await reload();
    } catch (error) {
      const notPicked = error instanceof EngineError && error.code === "local.folder_not_picked";
      toast.error(msg(notPicked ? "project_repositories.not_picked" : "project_repositories.failed"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <SettingsRow
        inline
        icon={GitFork}
        label={msg("project_repositories.title")}
        description={msg("project_repositories.description")}
      >
        <PathPickerButton
          kind="folder"
          disabled={busy || !data || !may}
          take={openFolder}
          onPick={(path) => void save("addRepository", path)}
        />
      </SettingsRow>
      {data && data.tracked.length + data.suggested.length > 0 && (
        <ul aria-label={msg("project_repositories.title")} className="pb-2">
          {data.tracked.map((entry) => (
            <RepositoryRow key={entry.path} name={entry.name} path={entry.path} note={note(entry)}>
              {!entry.found && (
                <Button
                  size="xs"
                  variant="ghost"
                  disabled={busy || !may}
                  aria-label={formatMsg("project_repositories.remove_name", { name: entry.name })}
                  onClick={() => void save("removeRepository", entry.path)}
                >
                  {msg("project_repositories.remove")}
                </Button>
              )}
            </RepositoryRow>
          ))}
          {data.suggested.map(({ name, path }) => (
            <RepositoryRow key={path} name={name} path={path} note={msg("project_repositories.suggested")}>
              <Button
                size="xs"
                variant="outline"
                disabled={busy || !may}
                aria-label={formatMsg("project_repositories.add_name", { name })}
                onClick={() => void save("addRepository", path)}
              >
                {msg("project_repositories.add")}
              </Button>
            </RepositoryRow>
          ))}
        </ul>
      )}
    </>
  );
}
