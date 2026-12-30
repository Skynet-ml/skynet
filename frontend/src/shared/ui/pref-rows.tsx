"use client";

import * as React from "react";

import { Bone } from "@/shared/ui/skeleton";
import { cn } from "@/shared/lib/utils";
import type { Icon } from "@/shared/ui/icons";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Switch } from "@/shared/ui/primitives/switch";
import { SETTINGS_SELECT_CLASS, SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

export interface PrefOption<T extends string> {
  value: T;
  label: string;
  icon?: Icon;
}

/** A settings row with a menu of named choices, one icon for each. A pick applies at once. */
export function PrefSelect<T extends string>({
  icon,
  label,
  description,
  value,
  options,
  onChange,
  onOpenChange,
  className,
}: {
  icon: Icon;
  label: string;
  description?: string;
  /** Null while the saved choice loads. */
  value: T | null;
  options: Array<PrefOption<T>>;
  onChange: (next: T) => void;
  onOpenChange?: (open: boolean) => void;
  className?: string;
}) {
  return (
    <SettingsRow icon={icon} label={label} description={description}>
      {value === null ? (
        <Bone className="h-8 w-full sm:w-[180px]" />
      ) : (
        <Select value={value} onValueChange={(v) => onChange(v as T)} onOpenChange={onOpenChange}>
          <SelectTrigger
            size="sm"
            aria-label={label}
            className={cn(TOUCH_FIELD_SM, SETTINGS_SELECT_CLASS, className)}
            // Two devices can have the same name.
            widthFor={[...new Set(options.map((option) => option.label))]}
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {options.map(({ value: option, label: text, icon: OptionIcon }) => (
              <SelectItem key={option} value={option}>
                <span className="flex min-w-0 items-center gap-2">
                  {OptionIcon && (
                    <OptionIcon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                  )}
                  <span className="truncate">{text}</span>
                </span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </SettingsRow>
  );
}

/** A settings row with an on/off switch that applies at once. */
export function PrefSwitch({
  icon,
  label,
  description,
  checked,
  disabled,
  onChange,
}: {
  icon: Icon;
  label: string;
  description: React.ReactNode;
  /** Null while the saved choice loads. */
  checked: boolean | null;
  disabled?: boolean;
  onChange: (next: boolean) => void;
}) {
  const id = React.useId();
  return (
    <SettingsRow
      inline
      icon={icon}
      label={<span id={id}>{label}</span>}
      description={<span id={`${id}-hint`}>{description}</span>}
    >
      {checked === null ? (
        <Bone className="h-5 w-9 rounded-full" />
      ) : (
        <Switch
          checked={checked}
          onCheckedChange={onChange}
          disabled={disabled}
          aria-labelledby={id}
          aria-describedby={`${id}-hint`}
        />
      )}
    </SettingsRow>
  );
}
