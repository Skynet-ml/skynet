"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { BookOpenText, Cpu, TextAlignLeft } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { SettingsRow } from "@/shared/ui/settings-row";


/** The rows of the settings page: guides on or off, who writes them, and how. */
export function ReviewGuideSettings({
  on,
  onToggle,
  modelMenu,
  onModelReset,
  instructions,
  onInstructions,
}: {
  on: boolean;
  onToggle: (on: boolean) => void;
  /** The model menu of the composer. */
  modelMenu: React.ReactNode;
  /** Goes back to the model of all short texts. Missing when that model writes the guides now. */
  onModelReset?: () => void;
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
        label={msg("review_guides.setting")}
        description={msg("review_guides.setting_more")}
        inline
      >
        <Switch checked={on} onCheckedChange={onToggle} aria-label={msg("review_guides.setting")} />
      </SettingsRow>
      {on && (
        <>
          <SettingsRow icon={Cpu} label={msg("review_guides.model")} description={msg("review_guides.model_more")}>
            {onModelReset && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="text-muted-foreground"
                onClick={onModelReset}
              >
                {msg("review_guides.reset")}
              </Button>
            )}
            {modelMenu}
          </SettingsRow>
          <SettingsRow
            icon={TextAlignLeft}
            label={msg("review_guides.instructions")}
            description={msg("review_guides.instructions_more")}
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
                {msg("review_guides.reset")}
              </Button>
            )}
          </SettingsRow>
          <Textarea
            dir="auto"
            rows={4}
            value={draft}
            aria-label={msg("review_guides.instructions")}
            placeholder={msg("review_guides.instructions_hint")}
            className="text-sm"
            onChange={(event) => setDraft(event.target.value)}
            onBlur={save}
          />
        </>
      )}
    </div>
  );
}
