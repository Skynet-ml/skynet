"use client";

import { SearchInput } from "@/shared/ui/search-input";

interface SearchFieldProps {
  value: string;
  onValueChange: (next: string) => void;
  placeholder: string;
  className?: string;
}

/**
 * The app's search bar for a plain text filter.
 * Escape clears the text, or blurs the field when it is empty.
 */
export function SearchField({ value, onValueChange, placeholder, className }: SearchFieldProps) {
  return (
    <SearchInput
      value={value}
      onChange={(e) => onValueChange(e.target.value)}
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        if (value) onValueChange("");
        else e.currentTarget.blur();
      }}
      onClear={() => onValueChange("")}
      placeholder={placeholder}
      aria-label={placeholder}
      className={className}
    />
  );
}
