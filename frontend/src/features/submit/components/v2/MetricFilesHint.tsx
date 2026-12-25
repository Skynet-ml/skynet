"use client";

import { msg } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";

/**
 * Where the setup agent's ascent.toml and metric.py are. Only a chat's pane has
 * the Files tab, so with no `onOpenFiles` (the /submit page) the hint names
 * no tab and shows no button.
 */
export function MetricFilesHint({ onOpenFiles }: { onOpenFiles?: () => void }) {
  return (
    <div className="flex flex-col items-start gap-3 px-4 py-5 text-sm text-muted-foreground sm:px-6">
      <p>
        {msg(onOpenFiles ? "submit.v2.metric.code_in_changes" : "submit.v2.metric.code_by_agent")}
      </p>
      {onOpenFiles && (
        <Button variant="outline" onClick={onOpenFiles}>
          {msg("submit.v2.metric.open_changes")}
        </Button>
      )}
    </div>
  );
}
