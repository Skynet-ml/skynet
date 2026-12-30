"use client";

import { PrefSelect } from "@/shared/ui/pref-rows";
import type { EditorList } from "@/shared/lib/desktop-editors";
import { msg } from "@/shared/lib/messages";
import { Code } from "@/shared/ui/icons";
import { SettingsRow } from "@/shared/ui/settings-row";

/** The default editor, as a row of the Code settings tab. */
export function EditorSetting({
  list,
  onChoose,
}: {
  list: EditorList;
  onChoose: (editorId: string) => void;
}) {
  if (!list.chosen)
    return (
      <SettingsRow icon={Code} label={msg("open_in_editor.setting")} description={msg("open_in_editor.setting_none")}>
        {null}
      </SettingsRow>
    );
  return (
    <PrefSelect
      icon={Code}
      label={msg("open_in_editor.setting")}
      description={msg("open_in_editor.setting_hint")}
      value={list.chosen}
      options={list.editors.map(({ id, label }) => ({ value: id, label, icon: Code }))}
      onChange={onChoose}
    />
  );
}
