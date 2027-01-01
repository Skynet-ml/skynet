"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { folderName, listConversations } from "@/features/agent-panel";
import { engineCall, useEngineRead } from "@/features/local-engine";
import type { BrowserAccess } from "@/features/local-engine/types";
import { EngineLoadFailed } from "@/features/settings";
import { msg } from "@/shared/lib/messages";
import { AgentRobot, Folder } from "@/shared/ui/icons";
import { PrefSelect } from "@/shared/ui/pref-rows";
import { PairedFields } from "@/shared/ui/paired-may";

type Choice = "general" | "on" | "off";

/** The choice of one project, which wins over the general one. */
function ProjectAccess({ folder }: { folder: string }) {
  const read = React.useCallback(
    () => engineCall<BrowserAccess>("devices", "agentAccess", folder),
    [folder],
  );
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [saved, setSaved] = React.useState<BrowserAccess | null>(null);
  const [saving, setSaving] = React.useState(false);
  const access = saved ?? data;
  if (!shown) return null;
  if (failed && !access) {
    return <EngineLoadFailed busy={refreshing} onRetry={() => void reload()} />;
  }
  const change = async (choice: Choice) => {
    if (saving) return;
    setSaving(true);
    try {
      const on = choice === "general" ? null : choice === "on";
      setSaved(await engineCall<BrowserAccess>("devices", "setAgentAccess", { on, folder }));
    } catch {
      toast.error(msg("settings.upkeep.save_failed"));
    } finally {
      setSaving(false);
    }
  };
  return (
    <PairedFields call="POST /local/engine/v1/devices/setAgentAccess">
      <PrefSelect<Choice>
        icon={AgentRobot}
        label={msg("devices.project_access")}
        description={msg("devices.project_access_hint")}
        value={access && (access.folder === null ? "general" : access.folder ? "on" : "off")}
        options={[
          { value: "general", label: msg("settings.worktrees.project.general") },
          { value: "on", label: msg("settings.browser.access_on") },
          { value: "off", label: msg("settings.browser.access_off") },
        ]}
        onChange={(choice) => void change(choice)}
      />
    </PairedFields>
  );
}

/** Whether the agents of one project may use the devices. Nothing without a project on this computer. */
export function DeviceProjectAccess() {
  const [projects, setProjects] = React.useState<string[]>([]);
  const [picked, setPicked] = React.useState<string | null>(null);
  React.useEffect(() => {
    let gone = false;
    listConversations({ previews: false })
      .then((chats) => {
        const paths = (chats ?? []).flatMap(({ workspace }) =>
          workspace?.provider === "local" && workspace.path ? [workspace.path] : [],
        );
        if (!gone) setProjects([...new Set(paths)]);
      })
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, []);
  const project = picked ?? projects[0];
  if (!project) return null;
  const names = projects.map(folderName);
  return (
    <>
      <PrefSelect
        icon={Folder}
        label={msg("settings.browser.project")}
        description={msg("settings.browser.project.description")}
        value={project}
        options={projects.map((path, i) => ({
          value: path,
          // Two projects with one folder name need their full paths.
          label: names.filter((name) => name === names[i]).length > 1 ? path : names[i]!,
          icon: Folder,
        }))}
        onChange={setPicked}
      />
      <ProjectAccess key={project} folder={project} />
    </>
  );
}
