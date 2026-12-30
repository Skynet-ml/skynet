"use client";

import { useState } from "react";

import { screenText } from "@/shared/lib/screen-texts";
import { Sparkle } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TextBone } from "@/shared/ui/skeleton";
import { MIN_PROMPTS, type WrappedReport } from "../types";
import { WrappedStory } from "./WrappedStory";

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
  const text = screenText("wrapped");
  const [open, setOpen] = useState(false);
  if (failed)
    return (
      <div className="py-3">
        <InlineErrorRow
          title={text("failed")}
          message={text("failed_help")}
          action={<RetryIconButton label={text("retry")} loading={retrying} onClick={onRetry} />}
        />
      </div>
    );
  const enough = report !== null && report.prompts >= MIN_PROMPTS;
  return (
    <>
      <SettingsRow
        icon={Sparkle}
        label={text("name", { year })}
        description={
          report === null ? (
            <TextBone>{text("about")}</TextBone>
          ) : enough ? (
            text("about")
          ) : (
            text("too_few", { count: report.prompts, least: MIN_PROMPTS })
          )
        }
      >
        {(enough || report === null) && (
          <Button size="sm" variant="outline" disabled={!enough} onClick={() => setOpen(true)}>
            {text("open")}
          </Button>
        )}
      </SettingsRow>
      {enough && <WrappedStory report={report} open={open} onOpenChange={setOpen} />}
    </>
  );
}
