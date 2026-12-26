import * as React from "react";

import { cn } from "@/shared/lib/utils";

/** The muted leading icon of every settings row and section title. */
export const SETTINGS_ICON_CLASS = "size-4 shrink-0 text-muted-foreground";
/** The title of every settings row and section. */
export const SETTINGS_TITLE_CLASS = "text-sm font-medium text-foreground";
/** The one-line help under a settings title. */
export const SETTINGS_DESCRIPTION_CLASS = "text-xs text-muted-foreground/80";

/** The frame of a settings row. A list that follows a row is its content, so no line divides them. */
export function settingsRowClass({ inline, described }: { inline: boolean; described: boolean }) {
  return cn(
    "flex border-b border-border/40 py-3 last:border-b-0 has-[+ul]:border-b-0 sm:flex-row sm:justify-between sm:gap-4",
    inline ? "justify-between gap-4" : "flex-col items-stretch gap-3",
    // One line of text shares its center line with the control.
    described ? "sm:items-start" : "sm:items-center",
    inline && (described ? "items-start" : "items-center"),
  );
}

/** The width of a choice menu in a settings row. A longer value, as in Hebrew, grows it and is not cut. */
export const SETTINGS_SELECT_CLASS = "w-full min-w-0 sm:w-auto sm:min-w-[180px]";

interface SettingsRowProps {
  label: React.ReactNode;
  description?: React.ReactNode;
  icon?: React.ComponentType<{ className?: string }>;
  /** Keep a switch or one icon button on the title line on a phone. A wider control goes below the text. */
  inline?: boolean;
  /** A control on one line needs the full row on a narrow phone, so there it starts at the row's edge. */
  wide?: boolean;
  children: React.ReactNode;
}

/**
 * A label/description-on-the-leading-side, control-on-the-trailing-side row.
 *
 * The shared building block for the Settings modal and any modal that wants the
 * same visual rhythm (e.g. the share dialog) — a bottom border per row, a small
 * leading icon, and a right-aligned control slot.
 */
export function SettingsRow({
  label,
  description,
  icon: Icon,
  inline = false,
  wide = false,
  children,
}: SettingsRowProps) {
  return (
    <div className={settingsRowClass({ inline, described: Boolean(description) })}>
      <div className="flex items-start gap-3 flex-1 min-w-0">
        {Icon && <Icon className={`${SETTINGS_ICON_CLASS} mt-0.5`} aria-hidden="true" />}
        <div className="flex flex-col gap-0.5 min-w-0">
          <span className={SETTINGS_TITLE_CLASS}>{label}</span>
          {description && (
            <span className={cn(SETTINGS_DESCRIPTION_CLASS, "text-pretty")}>{description}</span>
          )}
        </div>
      </div>
      <div
        className={cn(
          "flex min-w-0 flex-wrap items-center gap-2 [&>*]:max-w-full sm:w-auto sm:shrink-0 sm:justify-end",
          inline ? "shrink-0 justify-end" : "w-full",
          // The icon and its gap: the control starts on the text line where the phone has the room.
          !inline && Icon && (wide ? "min-[390px]:ps-7 sm:ps-0" : "min-[340px]:ps-7 sm:ps-0"),
        )}
      >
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
