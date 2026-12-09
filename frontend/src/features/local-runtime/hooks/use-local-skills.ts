"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import type { SkillMention } from "@/shared/ui/agent/file-mentions";

/**
 * The installed skills for the composer's "@" menu, as Codex lists them.
 * `folder` is the chat's local folder, whose project skills join the list.
 * Hosted builds never call the route (it 404s there) and get undefined.
 */
export function useLocalSkills(folder: string | null): SkillMention[] | undefined {
  const local = isLocalMode();
  const [skills, setSkills] = React.useState<SkillMention[] | undefined>(undefined);
  React.useEffect(() => {
    if (!local) return;
    let active = true;
    const query = folder ? `?folder=${encodeURIComponent(folder)}` : "";
    fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/skills${query}`, { method: "GET" })
      .then((res) => (res.ok ? (res.json() as Promise<{ skills: SkillMention[] }>) : null))
      .then((body) => {
        if (active && body) setSkills(body.skills);
      })
      // A missing list only hides the menu's skills section.
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [local, folder]);
  return local ? skills : undefined;
}
