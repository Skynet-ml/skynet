"use client";

import { PrefSelect } from "@/shared/ui/pref-rows";
import type { EditorList } from "@/shared/lib/desktop-editors";
import { screenText } from "@/shared/lib/screen-texts";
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
  const text = screenText("open_in_editor");
  if (!list.chosen)
    return (
      <SettingsRow icon={Code} label={text("setting")} description={text("setting_none")}>
        {null}
      </SettingsRow>
    );
  return (
    <PrefSelect
      icon={Code}
      label={text("setting")}
      description={text("setting_hint")}
      value={list.chosen}
      options={list.editors.map(({ id, label }) => ({ value: id, label, icon: Code }))}
      onChange={onChoose}
    />
  );
}
