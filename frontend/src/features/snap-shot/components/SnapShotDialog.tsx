"use client";

import { FOCUS_RING } from "@/shared/lib/focus-ring";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { AppWindow, Crosshair } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Bone, TextBone } from "@/shared/ui/skeleton";
import type { SnapSource, SnapTarget } from "../types";

interface SnapShotDialogProps {
  open: boolean;
  source: SnapSource;
  /** The user can also draw an area. */
  area: boolean;
  onOpenChange: (open: boolean) => void;
  /** Take the picture and put it in the draft. */
  onCapture: (target: SnapTarget) => void;
  /** Open the Screen Recording page of the macOS settings. */
  onOpenPermission: () => void;
  onRestart: () => void;
}

const GRID = "grid grid-cols-2 gap-3 sm:grid-cols-3";

/** Choose a window or an area to capture. Without the macOS permission it says how to allow it. */
export function SnapShotDialog({ open, onOpenChange, source, area, ...rest }: SnapShotDialogProps) {
  const blocked = source.status === "no-permission" || source.status === "needs-restart";
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className={
          blocked
            ? "w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md"
            : "w-[min(44rem,92vw)] max-w-[min(44rem,92vw)] sm:max-w-[min(44rem,92vw)]"
        }
      >
        {blocked ? (
          <Permission restart={source.status === "needs-restart"} {...rest} />
        ) : (
          <>
            <DialogTitleRow title={msg("snap_shot.choose_title")} description={msg("snap_shot.choose_body")} />
            <div aria-busy={source.status === "loading"} className={GRID}>
              {source.status === "loading" &&
                [0, 1, 2].map((n) => (
                  <div key={n} aria-hidden="true" className="flex flex-col gap-1.5">
                    <Bone className="aspect-video w-full" />
                    <span className="text-xs">
                      <TextBone>{msg("snap_shot.choose_title")}</TextBone>
                    </span>
                  </div>
                ))}
              {source.status === "ready" &&
                source.windows.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => rest.onCapture({ kind: "window", id: item.id })}
                    className={cn(
                      "group flex min-w-0 cursor-pointer flex-col gap-1.5 text-start",
                      FOCUS_RING,
                    )}
                  >
                    <span className="grid aspect-video w-full place-items-center overflow-hidden border border-border/60 bg-muted/30 transition-colors duration-150 group-hover:border-primary">
                      {item.preview ? (
                        // A data URL of this computer; the image service cannot read it.
                        <img
                          src={item.preview}
                          alt=""
                          className="size-full object-cover object-top"
                        />
                      ) : (
                        <AppWindow className="size-6 text-muted-foreground" aria-hidden="true" />
                      )}
                    </span>
                    <span className="flex w-full min-w-0 flex-col text-xs">
                      <bdi className="truncate font-medium">{item.app}</bdi>
                      <bdi className="truncate text-muted-foreground">{item.title}</bdi>
                    </span>
                  </button>
                ))}
            </div>
            {source.status === "ready" && source.windows.length === 0 && (
              <p className="text-sm text-muted-foreground">{msg(area ? "snap_shot.no_windows" : "snap_shot.no_windows_only")}</p>
            )}
            {area && (
              <DialogFooter>
                <Button
                  type="button"
                  variant="outline"
                  className="col-span-full"
                  disabled={source.status === "loading"}
                  onClick={() => rest.onCapture({ kind: "area" })}
                >
                  <Crosshair aria-hidden="true" />
                  {msg("snap_shot.area")}
                </Button>
              </DialogFooter>
            )}
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

function Permission({
  restart,
  onOpenPermission,
  onRestart,
}: Pick<SnapShotDialogProps, "onOpenPermission" | "onRestart"> & { restart: boolean }) {
  return (
    <>
      <DialogTitleRow
        title={msg(restart ? "snap_shot.restart_title" : "snap_shot.permission_title")}
        description={msg(restart ? "snap_shot.restart_body" : "snap_shot.permission_body")}
      />
      {!restart && (
        <ol className="flex list-decimal flex-col gap-1.5 ps-5 text-sm">
          <li>{msg("snap_shot.permission_step_1")}</li>
          <li>{msg("snap_shot.permission_step_2")}</li>
          <li>{msg("snap_shot.permission_step_3")}</li>
        </ol>
      )}
      <DialogFooter>
        <Button
          type="button"
          className="col-span-full"
          onClick={restart ? onRestart : onOpenPermission}
        >
          {msg(restart ? "snap_shot.restart" : "snap_shot.open_settings")}
        </Button>
      </DialogFooter>
    </>
  );
}
