import { Fragment, type ReactNode } from "react";

import { cn } from "@/shared/lib/utils";
import type { Icon } from "@/shared/ui/icons";

export type InfoRow = {
  icon: Icon;
  label: string;
  value: ReactNode;
  /** `ltr` for emails, paths and other Latin-only values. */
  dir?: "ltr" | "auto";
  /** Cut a long value to one line with an ellipsis; the full text shows on hover. */
  truncate?: boolean;
};

/**
 * The one layout for an info tooltip's facts: an icon and a muted label at
 * the start, the value at the end. `text-end` mirrors the value side in RTL.
 */
export function InfoRows({ rows, className }: { rows: readonly InfoRow[]; className?: string }) {
  return (
    <dl className={cn("grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1", className)}>
      {rows.map(({ icon: RowIcon, label, value, dir, truncate }) => (
        <Fragment key={label}>
          <dt className="flex items-center gap-1.5 whitespace-nowrap text-muted-foreground">
            <RowIcon className="size-3.5 shrink-0" aria-hidden="true" />
            {label}
          </dt>
          <dd
            title={truncate && typeof value === "string" ? value : undefined}
            className={cn(
              "min-w-0 text-end font-medium tabular-nums",
              truncate ? "truncate" : "[overflow-wrap:anywhere]",
            )}
          >
            {dir ? <bdi dir={dir}>{value}</bdi> : value}
          </dd>
        </Fragment>
      ))}
    </dl>
  );
}
