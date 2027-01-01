"use client";

import type { ReactNode } from "react";

import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";

interface LoadingStateBase {
  /** Visible caption under the spinner (also what screen readers announce). */
  label?: string;
  /** Screen-reader-only label when there is no visible caption. */
  srLabel?: string;
  /** Route-level fallback: a taller box, and the ring at its startup-screen size. */
  fullPage?: boolean;
  /** The bones of a short load, in the shape of the content. Without it, a few lines of text. */
  skeleton?: ReactNode;
  className?: string;
}

type LoadingStateProps = LoadingStateBase &
  (
    | {
        /** From `useWait`: null is a short load. */
        wait: Wait | null;
        name?: undefined;
      }
    | {
        wait?: undefined;
        /** What loads, such as "artifact-file". Its past times give the forecast. */
        name: string;
      }
  );

/**
 * The app's one loader for content whose shape is not known yet: an artifact, a drawing, a page
 * that a link opens. A short load shows bones, and a load that the forecast calls slow shows the
 * startup screen's ring at once. It is never blank. Content with a known layout shows its own
 * skeleton instead.
 */
export function LoadingState({ wait, name, ...view }: LoadingStateProps) {
  if (name !== undefined) return <TimedLoading name={name} {...view} />;
  return <LoadingView slow={wait !== null} {...view} />;
}

function TimedLoading({ name, ...view }: LoadingStateBase & { name: string }) {
  const wait = useWait({ key: `load:${name}`, active: true, endsOnUnmount: true });
  return <LoadingView slow={wait !== null} {...view} />;
}

function LoadingView({
  slow,
  label,
  srLabel,
  fullPage = false,
  skeleton,
  className,
}: LoadingStateBase & { slow: boolean }) {
  if (!slow) {
    return (
      <div role="status" className={cn("w-full", fullPage && "min-h-[60dvh]", className)}>
        <span className="sr-only">{label ?? srLabel ?? msg("share.loading")}</span>
        <div aria-hidden="true">{skeleton ?? <TextBones fullPage={fullPage} />}</div>
      </div>
    );
  }
  return (
    <div
      role="status"
      className={cn(
        "flex flex-col items-center justify-center gap-4 py-10",
        fullPage && "min-h-[60dvh]",
        className,
      )}
    >
      <Spinner now size={fullPage ? "boot" : "page"} className="text-primary" />
      {label ? (
        <p className="text-center text-sm text-muted-foreground">{label}</p>
      ) : (
        <span className="sr-only">{srLabel ?? msg("share.loading")}</span>
      )}
    </div>
  );
}

const LINES = ["w-11/12", "w-4/5", "w-full", "w-3/5"];

/** Bones of content without a known shape: a page adds a title and a second paragraph. */
function TextBones({ fullPage }: { fullPage: boolean }) {
  const lines = LINES.map((width) => <Bone key={width} className={cn("h-3.5", width)} />);
  if (!fullPage) return <div className="space-y-3 p-4">{lines}</div>;
  return (
    <div className="mx-auto w-full max-w-3xl space-y-8 px-4 py-10">
      <Bone className="h-7 w-2/5" />
      <div className="space-y-3">{lines}</div>
      <Bone className="h-48 w-full" />
      <div className="space-y-3">{lines}</div>
    </div>
  );
}
