"use client";

import type { ReactNode } from "react";
import { HelpTip } from "@/shared/ui/help-tip";

/**
 * One model role as the wizard explains it: the role as a label above the
 * picker, with what the role does in the label's tooltip, and the chip or
 * the actions that change it below. The chip names the model.
 */
export function ModelRoleRow({
  id,
  role,
  description,
  tip,
  actions,
  children,
}: {
  id?: string;
  role?: ReactNode;
  description?: string;
  tip?: string;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  const help = [tip, description].filter(Boolean).join(" ");
  const roleNode = help ? <HelpTip text={help}>{role}</HelpTip> : role;
  return (
    <div
      id={id}
      tabIndex={-1}
      className="space-y-2 rounded-lg outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
    >
      {role && (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
          <span className="font-medium">{roleNode}</span>
        </div>
      )}
      {children}
      {actions ? <div className="flex flex-wrap gap-2">{actions}</div> : null}
    </div>
  );
}
