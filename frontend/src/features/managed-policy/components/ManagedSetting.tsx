"use client";

import { useId, type ReactNode } from "react";

import { screenText } from "@/shared/lib/screen-texts";
import { Lock } from "@/shared/ui/icons";
import type { ManagedPolicy } from "../types";

const text = screenText("managed_policy");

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
      <p id={note} className="flex items-start gap-3 pb-3 text-xs text-foreground">
        <Lock className="mt-px size-4 shrink-0 text-muted-foreground" aria-hidden />
        <span className="min-w-0 text-pretty">
          <bdi>{text("locked", { organization: policy.organization })}</bdi>{" "}
          {policy.reason && <bdi>{policy.reason}</bdi>}{" "}
          {policy.supportUrl && (
            <a
              href={policy.supportUrl}
              target="_blank"
              rel="noreferrer"
              className="underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {text("support")}
            </a>
          )}
        </span>
      </p>
    </div>
  );
}
