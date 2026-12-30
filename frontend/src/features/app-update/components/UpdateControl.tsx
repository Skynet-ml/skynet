"use client";

import { updateProgressLabel } from "@/shared/layout/update-button";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { screenText } from "@/shared/lib/screen-texts";
import { cn } from "@/shared/lib/utils";
import { IconSwap } from "@/shared/ui/icon-swap";
import { ArrowClockwise, DownloadSimple, WarningCircle } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import type { OpenChat, UpdateActions, UpdateState } from "../types";
import { useUpdateStep } from "./use-update-step";

/** The update at the end of the account row in the sidebar. It shows only when there is something to do. */
export function UpdateControl(props: {
  state: UpdateState;
  chats: OpenChat[];
  notes: string[];
  actions: UpdateActions;
}) {
  const { state } = props;
  const text = screenText("app_update");
  const { run, dialog } = useUpdateStep(props);
  // A check runs often and by itself, so the sidebar says nothing about it.
  if (state.kind === "current" || state.kind === "checking") return null;
  if (state.kind === "failed" && state.step === "check") return null;

  const label =
    state.kind === "failed"
      ? text(`failed_${state.step}_retry`)
      : text(`${state.kind}_tip`, { version: state.version });
  const detail =
    state.kind === "downloading"
      ? updateProgressLabel(state.progress, getActiveIntlLocale())
      : null;
  const Mark =
    state.kind === "failed"
      ? WarningCircle
      : state.kind === "ready"
        ? ArrowClockwise
        : DownloadSimple;
  return (
    <>
      <TooltipButton tooltip={detail ?? label}>
        {/* Not `disabled`: a disabled button gets no hover, so its tooltip would not open. */}
        <Button
          size="icon-sm"
          variant="ghost"
          aria-label={detail ?? label}
          aria-disabled={!run || undefined}
          onClick={run ?? undefined}
          className={cn(
            "shrink-0 text-muted-foreground hover:text-foreground",
            !run && "cursor-default",
            state.kind === "ready" && "text-primary hover:text-primary",
            state.kind === "failed" && "text-destructive hover:text-destructive",
          )}
        >
          <IconSwap id={run ? state.kind : "busy"}>
            {run ? <Mark className="size-4" aria-hidden="true" /> : <Spinner now />}
          </IconSwap>
        </Button>
      </TooltipButton>
      {dialog}
    </>
  );
}
