"use client";

import type * as React from "react";
import { IconSwap } from "@/shared/ui/icon-swap";
import { X } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";

/**
 * The full-width Cancel / submit pair under a credential form's fields,
 * split into two equal halves in the same order as dialog footers.
 */
export function KeyFormActions({
  submitLabel,
  submitIcon,
  busy,
  busyName = "key-form-save",
  disabled,
  onSubmit,
  onCancel,
}: {
  submitLabel: string;
  submitIcon: React.ReactNode;
  busy: boolean;
  /** Names the submit work for its time forecast. */
  busyName?: string;
  disabled: boolean;
  onSubmit: () => void;
  onCancel: () => void;
}) {
  return (
    <div className="grid grid-cols-2 gap-2">
      <Button
        variant="outline"
        size="sm"
        onClick={onCancel}
        className={cn(TOUCH_FIELD_SM, "w-full")}
      >
        <X className="size-4" aria-hidden="true" />
        {msg("settings.keys.cancel")}
      </Button>
      <Button
        size="sm"
        onClick={onSubmit}
        disabled={disabled}
        aria-busy={busy || undefined}
        // The icon sits in its swap cell, so the button's own `has-[>svg]` padding does not apply.
        className={cn(TOUCH_FIELD_SM, "w-full px-2.5")}
      >
        <IconSwap id={busy ? "busy" : "submit"}>
          {busy ? <Spinner className="size-4" name={busyName} idle={submitIcon} /> : submitIcon}
        </IconSwap>
        {submitLabel}
      </Button>
    </div>
  );
}
