import * as React from "react";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";

/** A menu with one choice of a short list. */
export function Choice<T extends string>({
  id,
  label,
  value,
  options,
  placeholder,
  disabled,
  onChange,
}: {
  id?: string;
  /** The name when no `<label>` points at the menu. */
  label?: string;
  value: T | "";
  options: ReadonlyArray<{ value: T; text: React.ReactNode; disabled?: boolean }>;
  placeholder?: string;
  disabled?: boolean;
  onChange: (value: T) => void;
}) {
  return (
    // Inside a form, the select reports "" when a new value comes before its option. No option is empty.
    <Select value={value} onValueChange={(next) => next && onChange(next as T)} disabled={disabled}>
      <SelectTrigger id={id} aria-label={label} className="w-full min-w-0">
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        {options.map((each) => (
          <SelectItem key={each.value} value={each.value} disabled={each.disabled}>
            {each.text}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
