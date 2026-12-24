"use client";

import * as React from "react";
import { useCachedResource } from "@/shared/hooks/use-cached-resource";
import { ACCOUNT_SKILLS_KEY } from "@/shared/lib/account-skills";
import { fetchWithAuthRetry, listAccountSkills, type AccountSkill } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import type { SkillMention } from "@/shared/ui/agent/file-mentions";

const noAccountSkills = () => Promise.resolve({ skills: [] as AccountSkill[] });

/**
 * The skills for the composer's "@" menu, as Codex lists them. The Mac app
 * lists the installed ones; `folder` is the chat's local folder, whose project
 * skills join the list. The web lists the account's skills that are on, except
 * in a chat whose agent does not load them (`noSkills`): a setup chat, or a
 * chat of another user.
 */
export function useLocalSkills(
  folder: string | null,
  noSkills: boolean,
): SkillMention[] | undefined {
  const local = isLocalMode();
  const { data } = useCachedResource(
    ACCOUNT_SKILLS_KEY,
    local ? noAccountSkills : listAccountSkills,
  );
  const accountSkills = React.useMemo(() => data?.skills.filter((skill) => skill.enabled), [data]);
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
  if (local) return skills;
  return noSkills ? undefined : accountSkills;
}
