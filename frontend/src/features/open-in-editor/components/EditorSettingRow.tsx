"use client";

import { toast } from "react-toastify";
import { loadEditors, saveEditor, useEditors } from "@/shared/lib/desktop-editors";
import { msg } from "@/shared/lib/messages";
import { Code } from "@/shared/ui/icons";
import { PrefSelect } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { EditorSetting } from "./EditorSetting";

/** The default editor of this computer. It shows nothing in a browser and in an older desktop app. */
export function EditorSettingRow() {
  const { list, failed } = useEditors();
  if (typeof window === "undefined" || !window.skynetDesktop?.chooseEditor) return null;
  if (list)
    return (
      <EditorSetting
        list={list}
        onChoose={(id) =>
          void saveEditor(id).then((saved) => {
            if (!saved) toast.error(msg("open_in_editor.save_failed"));
          })
        }
      />
    );
  if (failed)
    return (
      <SettingsRow
        icon={Code}
        label={msg("open_in_editor.setting")}
        description={msg("open_in_editor.load_failed")}
      >
        <Button variant="outline" size="sm" onClick={() => void loadEditors()}>
          {msg("settings.retry")}
        </Button>
      </SettingsRow>
    );
  return (
    <PrefSelect
      icon={Code}
      label={msg("open_in_editor.setting")}
      description={msg("open_in_editor.setting_hint")}
      value={null}
      options={[]}
      onChange={() => {}}
    />
  );
}
