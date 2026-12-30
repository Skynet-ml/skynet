"use client";

import * as React from "react";
import type { Wait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { ArrowLeft } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { RowAction } from "./RowAction";

/** The page of one connector: what it is, its state, and the next step for it. */
export function ConnectorPage({
  open,
  logo,
  name,
  detail,
  status,
  wait,
  category,
  action,
  onClose,
  onClosed,
}: {
  open: boolean;
  logo: React.ReactNode;
  name: string;
  /** The host of its server, or what it is when it has none. */
  detail: string;
  /** Null while the lists load: bones then hold the place of the state and the action. */
  status: React.ReactNode;
  /** The wait for the state, from `useWait`. */
  wait: Wait | null;
  category?: string;
  action?: { label: string; busy?: boolean; disabled?: boolean; run: () => void };
  onClose: () => void;
  /** Runs when the dialog is gone and holds the focus no more; it gives the focus its next place. */
  onClosed: () => void;
}) {
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent
        showCloseButton={false}
        className="flex flex-col gap-0 overflow-hidden p-0"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          onClosed();
        }}
      >
        <DialogHeader className="shrink-0 border-b border-border/50 px-5 py-4 text-start">
          <div className="flex min-w-0 items-center gap-3">
            <RowAction label={msg("app.nav.back")} className="-ms-2 shrink-0" onClick={onClose}>
              <ArrowLeft className="size-4 rtl:rotate-180" />
            </RowAction>
            <span className="flex size-8 shrink-0 items-center justify-center" aria-hidden="true">
              {logo}
            </span>
            <div className="flex min-w-0 flex-col gap-0.5">
              <DialogTitle className="truncate text-start text-base! font-medium!">
                <bdi>{name}</bdi>
              </DialogTitle>
              <DialogDescription className="truncate text-start text-xs">
                <bdi>{detail}</bdi>
              </DialogDescription>
            </div>
          </div>
        </DialogHeader>
        <div className="flex min-h-16 shrink-0 items-center justify-between gap-3 px-5 py-4">
          <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            {status ?? (
              <span role="status" className="flex h-4 items-center gap-1">
                <span className="sr-only">{msg("share.loading")}</span>
                <Bone className="size-2 rounded-none" />
                <Bone className="h-3 w-20" />
              </span>
            )}
            {category && <span>{category}</span>}
          </div>
          {status === null && <Bone className="h-8 w-24 any-pointer-coarse:h-[44px]" />}
          {action && (
            <Button
              type="button"
              size="sm"
              className="shrink-0"
              disabled={action.busy || action.disabled}
              aria-busy={action.busy || undefined}
              onClick={action.run}
            >
              {action.busy && <Spinner size="sm" name="connector-page-action" idle={null} />}
              {action.label}
            </Button>
          )}
        </div>
        {status === null && (
          <WaitProgress
            wait={wait}
            label={msg("share.loading")}
            className="max-w-none px-5 pb-4"
          />
        )}
      </DialogContent>
    </Dialog>
  );
}
