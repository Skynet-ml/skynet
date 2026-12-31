"use client";

import { msg } from "@/shared/lib/messages";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { WEIGHTS } from "../weights";

const LEVELS = Object.keys(WEIGHTS) as Array<keyof typeof WEIGHTS>;

/** How much one computer counts when a chat goes to the least busy one. */
export function WeightSelect({
  name,
  value = WEIGHTS.normal,
  onChange,
  disabled,
}: {
  name: string;
  value?: number;
  onChange: (weight: number) => void;
  disabled: boolean;
}) {
  return (
    <Select
      disabled={disabled}
      value={LEVELS.find((level) => WEIGHTS[level] === value)}
      onValueChange={(level) => onChange(WEIGHTS[level as keyof typeof WEIGHTS])}
    >
      <SelectTrigger size="sm" aria-label={msg("computer_links.weight.label", { name })}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {LEVELS.map((level) => (
          <SelectItem key={level} value={level}>
            {msg(`computer_links.weight.${level}`)}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
