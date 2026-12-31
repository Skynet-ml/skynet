"use client";

import { useId, type ReactNode } from "react";

import { msg } from "@/shared/lib/messages";
import { Lock } from "@/shared/ui/icons";
import { cn } from "@/shared/lib/utils";
import type { ManagedPolicy } from "../types";

/** Who locked something, with the way to ask for a change. `text` replaces the usual line. */
export function ManagedNote({
  policy,
  text,
  id,
  className,
}: {
  policy: ManagedPolicy;
  text?: string;
  id?: string;
  className?: string;
}) {
  return (
    <p id={id} className={cn("flex items-start gap-3 text-xs text-foreground", className)}>
      <Lock className="mt-px size-4 shrink-0 text-muted-foreground" aria-hidden />
      <span className="min-w-0 text-pretty">
        <bdi>{text ?? msg("managed_policy.locked", { organization: policy.organization })}</bdi>{" "}
        {policy.reason && <bdi>{policy.reason}</bdi>}{" "}
        {policy.supportUrl && (
          <a
            href={policy.supportUrl}
            target="_blank"
            rel="noreferrer"
            className="underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {msg("managed_policy.support")}
          </a>
        )}
      </span>
    </p>
  );
}

/**
 * Put it around any settings row. With a policy, every control in the row is off, and a line
 * below says who locked it and why. Without one, the row stays as it is.
 */
export function ManagedSetting({
  policy,
  children,
}: {
  policy: ManagedPolicy | null | undefined;
  children: ReactNode;
}) {
  const note = useId();
  if (!policy) return children;
  return (
    <div className="border-b border-border/40 last:border-b-0">
      {/* A menu opens on pointer down, which a disabled fieldset does not stop. */}
      <fieldset
        disabled
        aria-describedby={note}
        className="min-w-0 [&_button]:pointer-events-none [&_input]:pointer-events-none [&>div]:border-b-0 [&>div]:pb-1.5"
      >
        {children}
      </fieldset>
      <ManagedNote id={note} policy={policy} className="pb-3" />
    </div>
  );
}
