"use client";

import * as React from "react";

import { folderName, listConversations } from "@/features/agent-panel";
import type { EngineMcpServer } from "@/features/local-engine/types";
import { formatMsg, msg } from "@/shared/lib/messages";
import { Folder, Plug } from "@/shared/ui/icons";
import { PrefSelect } from "@/shared/ui/pref-rows";

type Choice = "general" | "on" | "off";

/** The switches of one project, which win over the general ones. Nothing without a project on this computer. */
export function EngineMcpProjectSwitches({
  servers,
  disabled,
  onChange,
}: {
  /** The general servers. */
  servers: readonly EngineMcpServer[];
  disabled: boolean;
  /** `on` is null when the project follows the general switch again. */
  onChange: (server: EngineMcpServer, folder: string, on: boolean | null) => void;
}) {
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
  if (!project || servers.length === 0) return null;
  const names = projects.map(folderName);
  return (
    <>
      <PrefSelect
        icon={Folder}
        label={msg("settings.browser.project")}
        description={msg("connectors.engine_mcp.project_hint")}
        value={project}
        options={projects.map((path, i) => ({
          value: path,
          // Two projects with one folder name need their full paths.
          label: names.filter((name) => name === names[i]).length > 1 ? path : names[i]!,
          icon: Folder,
        }))}
        onChange={setPicked}
      />
      {servers.map((server) => {
        const own = server.folders?.find(({ folder }) => folder === project);
        return (
          <PrefSelect<Choice>
            key={server.name}
            icon={Plug}
            label={formatMsg("connectors.engine_mcp.in_project", { name: server.name })}
            value={own ? (own.on ? "on" : "off") : "general"}
            options={[
              { value: "general", label: msg("settings.worktrees.project.general") },
              { value: "on", label: msg("settings.browser.access_on") },
              { value: "off", label: msg("settings.browser.access_off") },
            ]}
            onChange={(choice) => {
              if (!disabled)
                onChange(server, project, choice === "general" ? null : choice === "on");
            }}
          />
        );
      })}
    </>
  );
}
