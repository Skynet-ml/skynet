"use client";

import { useId, useState } from "react";
import { Disclosure } from "@/shared/ui/disclosure";
import { SelectCheckbox } from "@/shared/ui/select-checkbox";
import type { HelpAttachment } from "../types";

/** One thing that can go out: its checkbox, and the exact text behind it. */
export function Attachment({
  attachment,
  checked,
  disabled,
  onToggle,
}: {
  attachment: HelpAttachment;
  checked: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  return (
    <div className="flex min-w-0 items-start gap-3">
      <span className="flex min-h-[44px] items-center lg:min-h-[28px]">
        <SelectCheckbox
          checked={checked}
          disabled={disabled}
          ariaLabel={attachment.label}
          onToggle={onToggle}
        />
      </span>
      <div className="min-w-0 flex-1 lg:pt-0.5">
        <Disclosure id={id} label={attachment.label} open={open} onOpenChange={setOpen}>
          <pre
            dir="ltr"
            tabIndex={open ? 0 : -1}
            className="mb-2 max-h-40 overflow-auto border border-border/60 bg-muted/30 p-2 text-start font-mono text-xs whitespace-pre-wrap [overflow-wrap:anywhere]"
          >
            {attachment.content}
          </pre>
        </Disclosure>
      </div>
    </div>
  );
}
