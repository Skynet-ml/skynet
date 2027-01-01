"use client";

import { LINK_ACCESS, type LinkAccess } from "@/features/local-engine/types";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { accessLabel } from "../text";

/** Chooses the most that a computer or an app may do on this computer. */
export function AccessSelect({
  value,
  onChange,
  label,
  disabled,
}: {
  value: LinkAccess;
  onChange: (access: LinkAccess) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <Select value={value} disabled={disabled} onValueChange={(next) => onChange(next as LinkAccess)}>
      <SelectTrigger aria-label={label} className="w-full">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {LINK_ACCESS.map((access) => (
          <SelectItem key={access} value={access}>
            {accessLabel(access)}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
