"use client";

import { useState } from "react";

import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { Sparkle } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TextBone } from "@/shared/ui/skeleton";
import { MIN_PROMPTS, type WrappedReport } from "../types";
import { WrappedStory } from "./WrappedStory";

/** Which computers the year counts. Nothing when no other computer is linked. */
function Computers({ read, missing }: NonNullable<WrappedReport["computers"]>) {
  return (
    <>
      {read > 1 && <span className="block">{msg("wrapped.computers", { count: read })}</span>}
      {missing.length > 0 && (
        <span className="block">
          {msg("wrapped.computers_missing", {
            names: new Intl.ListFormat(getActiveIntlLocale()).format(missing),
          })}
        </span>
      )}
    </>
  );
}

/** The row of the Usage settings tab that opens the story of the year. */
export function WrappedEntry({
  year,
  report,
  failed = false,
  retrying = false,
  onRetry,
}: {
  year: number;
  /** Null while it loads, or when it failed. */
  report: WrappedReport | null;
  failed?: boolean;
  retrying?: boolean;
  onRetry: () => void;
}) {
  const [open, setOpen] = useState(false);
  if (failed)
    return (
      <div className="py-3">
        <InlineErrorRow
          title={msg("wrapped.failed")}
          message={msg("wrapped.failed_help")}
          action={<RetryIconButton label={msg("wrapped.retry")} loading={retrying} onClick={onRetry} />}
        />
      </div>
    );
  const enough = report !== null && report.prompts >= MIN_PROMPTS;
  return (
    <>
      <SettingsRow
        icon={Sparkle}
        label={msg("wrapped.name", { year })}
        description={
          report === null ? (
            <TextBone>{msg("wrapped.about")}</TextBone>
          ) : (
            <>
              {enough
                ? msg("wrapped.about")
                : msg("wrapped.too_few", { count: report.prompts, least: MIN_PROMPTS })}
              {report.computers && <Computers {...report.computers} />}
            </>
          )
        }
      >
        {(enough || report === null) && (
          <Button size="sm" variant="outline" disabled={!enough} onClick={() => setOpen(true)}>
            {msg("wrapped.open")}
          </Button>
        )}
      </SettingsRow>
      {enough && <WrappedStory report={report} open={open} onOpenChange={setOpen} />}
    </>
  );
}
