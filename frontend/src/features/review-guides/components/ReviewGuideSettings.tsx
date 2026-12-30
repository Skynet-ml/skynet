"use client";

import * as React from "react";

import { screenText } from "@/shared/lib/screen-texts";
import { BookOpenText, Cpu, TextAlignLeft } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { SettingsRow } from "@/shared/ui/settings-row";

const text = screenText("review_guides");

/** The rows of the settings page: guides on or off, who writes them, and how. */
export function ReviewGuideSettings({
  on,
  onToggle,
  modelMenu,
  instructions,
  onInstructions,
}: {
  on: boolean;
  onToggle: (on: boolean) => void;
  /** The model menu of the composer. */
  modelMenu: React.ReactNode;
  instructions: string;
  onInstructions: (next: string) => void;
}) {
  const [draft, setDraft] = React.useState(instructions);
  const save = () => {
    if (draft.trim() !== instructions) onInstructions(draft.trim());
  };
  return (
    <div>
      <SettingsRow
        icon={BookOpenText}
        label={text("setting")}
        description={text("setting_more")}
        inline
      >
        <Switch checked={on} onCheckedChange={onToggle} aria-label={text("setting")} />
      </SettingsRow>
      {on && (
        <>
          <SettingsRow icon={Cpu} label={text("model")} description={text("model_more")}>
            {modelMenu}
          </SettingsRow>
          <SettingsRow
            icon={TextAlignLeft}
            label={text("instructions")}
            description={text("instructions_more")}
          >
            {draft && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="text-muted-foreground"
                onClick={() => {
                  setDraft("");
                  onInstructions("");
                }}
              >
                {text("reset")}
              </Button>
            )}
          </SettingsRow>
          <Textarea
            dir="auto"
            rows={4}
            value={draft}
            aria-label={text("instructions")}
            placeholder={text("instructions_hint")}
            className="text-sm"
            onChange={(event) => setDraft(event.target.value)}
            onBlur={save}
          />
        </>
      )}
    </div>
  );
}
