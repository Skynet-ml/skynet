"use client";

import * as React from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { listChatEnvironments, type ChatEnvironment } from "@/shared/lib/api";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg } from "@/shared/lib/messages";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
} from "@/shared/ui/compact-popover-menu";
import { Check, Cube, GearSix, Plus } from "@/shared/ui/icons";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { IconBone, Skeleton } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";

const LIST_KEY = "chat-environments";
const ROW_PX = 36;

/** The environment of the chat, for a caller that lets the user pick one. */
export interface EnvironmentChoice {
  /** The chat's environment; null for the user's default one. */
  value: string | null;
  onChange: (id: string | null) => void;
}

/** The name to show; the server names the first environment in English. */
function shownName(environment: ChatEnvironment): string {
  return environment.is_default && environment.name === "Default"
    ? msg("agent.workspace.environment.default_name")
    : environment.name;
}

/** The project menu's environments: pick one, change the picked one, or make a new one. */
export function EnvironmentMenu({
  value,
  onPick,
  onEdit,
}: {
  value: string | null;
  onPick: (id: string | null) => void;
  onEdit: (environment: ChatEnvironment | null) => void;
}) {
  const [environments, setEnvironments] = React.useState<ChatEnvironment[] | null>(null);
  const [failed, setFailed] = React.useState(false);
  React.useEffect(() => {
    const abort = new AbortController();
    listChatEnvironments(abort.signal)
      .then((list) => {
        if (!abort.signal.aborted) setEnvironments(list);
      })
      .catch(() => {
        if (!abort.signal.aborted) setFailed(true);
      });
    return () => abort.abort();
  }, []);

  const rows = useSkeletonRows(LIST_KEY, ROW_PX, 1);
  useRememberedCount(LIST_KEY, environments?.length ?? null);
  const loading = !environments && !failed;
  const wait = useWait({ key: LIST_KEY, active: loading, failed });

  const current = environments?.find((item) =>
    value === null ? item.is_default : item.id === value,
  );
  return (
    <>
      {failed && (
        <p role="alert" className="max-w-64 px-2.5 py-1 text-xs text-muted-foreground">
          {msg("agent.workspace.environment.load_failed")}
        </p>
      )}
      {loading && (
        <div className="relative">
          <SkeletonStatus>
            {/* The environments, then the row that edits the picked one. */}
            {Array.from({ length: rows + 1 }, (_, row) => (
              <div
                key={row}
                className="flex items-center gap-2 px-2.5 py-2 text-sm any-pointer-coarse:min-h-[44px]"
              >
                <IconBone />
                <Skeleton width={row === rows ? 136 : 96} />
              </div>
            ))}
          </SkeletonStatus>
          <WaitProgress floating wait={wait} label={msg("shared.agent.ui_loading")} />
        </div>
      )}
      {environments?.map((item) => (
        <button
          key={item.id}
          type="button"
          aria-current={item === current || undefined}
          onClick={() => onPick(item.is_default ? null : item.id)}
          className={COMPACT_POPOVER_ITEM_CLASS}
        >
          <Cube className={COMPACT_POPOVER_ICON_CLASS} aria-hidden />
          <span dir="auto" className="min-w-0 flex-1 truncate text-start">
            {shownName(item)}
          </span>
          {item === current && <Check className="size-3.5 shrink-0 text-foreground" aria-hidden />}
        </button>
      ))}
      {environments && value !== null && !current && (
        // The list leaves out archived ones, and a chat can still hold one.
        <div
          aria-current
          className="flex items-center gap-2 px-2.5 py-1.5 text-[0.8125rem] text-muted-foreground"
        >
          <Cube className={COMPACT_POPOVER_ICON_CLASS} aria-hidden />
          <span className="min-w-0 flex-1 truncate text-start">
            {msg("agent.workspace.environment.archived")}
          </span>
          <Check className="size-3.5 shrink-0" aria-hidden />
        </div>
      )}
      {current && (
        <button
          type="button"
          onClick={() => onEdit(current)}
          className={COMPACT_POPOVER_ITEM_CLASS}
        >
          <GearSix className={COMPACT_POPOVER_ICON_CLASS} aria-hidden />
          {msg("agent.workspace.environment.edit")}
        </button>
      )}
      <button type="button" onClick={() => onEdit(null)} className={COMPACT_POPOVER_ITEM_CLASS}>
        <Plus className={COMPACT_POPOVER_ICON_CLASS} aria-hidden />
        {msg("agent.workspace.environment.new")}
      </button>
    </>
  );
}
