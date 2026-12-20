import * as React from "react";

/** The muted leading icon of every settings row and section title. */
export const SETTINGS_ICON_CLASS = "size-4 shrink-0 text-muted-foreground";
/** The title of every settings row and section. */
export const SETTINGS_TITLE_CLASS = "text-sm font-medium text-foreground";
/** The one-line help under a settings title. */
export const SETTINGS_DESCRIPTION_CLASS = "text-xs text-muted-foreground/80";

interface SettingsRowProps {
  label: React.ReactNode;
  description?: React.ReactNode;
  icon?: React.ComponentType<{ className?: string }>;
  children: React.ReactNode;
}

/**
 * A label/description-on-the-leading-side, control-on-the-trailing-side row.
 *
 * The shared building block for the Settings modal and any modal that wants the
 * same visual rhythm (e.g. the share dialog) — a bottom border per row, a small
 * leading icon, and a right-aligned control slot.
 */
export function SettingsRow({ label, description, icon: Icon, children }: SettingsRowProps) {
  return (
    <div className="flex flex-col items-stretch gap-3 border-b border-border/40 py-3 last:border-b-0 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
      <div className="flex items-start gap-3 flex-1 min-w-0">
        {Icon && <Icon className={`${SETTINGS_ICON_CLASS} mt-0.5`} aria-hidden="true" />}
        <div className="flex flex-col gap-0.5 min-w-0">
          <span className={SETTINGS_TITLE_CLASS}>{label}</span>
          {description && <span className={SETTINGS_DESCRIPTION_CLASS}>{description}</span>}
        </div>
      </div>
      <div className="flex min-w-0 w-full flex-wrap items-center gap-2 [&>*]:max-w-full sm:w-auto sm:shrink-0 sm:justify-end">
        {children}
      </div>
    </div>
  );
}

/**
 * A section title in the settings row style: the muted icon and the row title.
 *
 * Not an `<h3>`: the unlayered global h3 rule outranks Tailwind's layered
 * `text-sm` and would draw the title at display size.
 */
export function SettingsHeading({
  icon: Icon,
  id,
  children,
}: {
  icon?: React.ComponentType<{ className?: string }>;
  id?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex min-w-0 items-center gap-3">
      {Icon && <Icon className={SETTINGS_ICON_CLASS} aria-hidden="true" />}
      <p id={id} role="heading" aria-level={3} className={SETTINGS_TITLE_CLASS}>
        {children}
      </p>
    </div>
  );
}
