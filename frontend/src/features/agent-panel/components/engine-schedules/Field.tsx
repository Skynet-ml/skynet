import * as React from "react";

/** One named field of the task editor. Without `htmlFor` the name belongs to the whole group. */
export function Field({
  label,
  htmlFor,
  hint,
  children,
}: {
  label: string;
  htmlFor?: string;
  hint?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div
      className="flex min-w-0 flex-col gap-1.5"
      {...(!htmlFor && { role: "group", "aria-label": label })}
    >
      {htmlFor ? (
        <label htmlFor={htmlFor} className="text-sm">
          {label}
        </label>
      ) : (
        <span className="text-sm">{label}</span>
      )}
      {children}
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}
