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
 * skills join the list. `account` is the Claude Code account of the next message
 * (`skillsAccount`); null gives no skills. The web lists the account's skills
 * that are on, except in a chat whose agent does not load them (`noSkills`): a
 * setup chat, or a chat of another user.
 */
export function useLocalSkills(
  folder: string | null,
  account: string | null,
  noSkills: boolean,
): SkillMention[] | undefined {
  const local = isLocalMode();
  const { data } = useCachedResource(
    ACCOUNT_SKILLS_KEY,
    local ? noAccountSkills : listAccountSkills,
  );
  const accountSkills = React.useMemo(() => data?.skills.filter((skill) => skill.enabled), [data]);
  const [loaded, setLoaded] = React.useState<{ account: string; skills: SkillMention[] } | null>(null);
  React.useEffect(() => {
    if (!local || account === null) return;
    let active = true;
    const query = new URLSearchParams({ claude_account: account });
    if (folder) query.set("folder", folder);
    fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/skills?${query.toString()}`, { method: "GET" })
      .then((res) => (res.ok ? (res.json() as Promise<{ skills: SkillMention[] }>) : null))
      .then((body) => {
        if (active && body) setLoaded({ account, skills: body.skills });
      })
      // A missing list only hides the menu's skills section.
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [local, folder, account]);
  // Another account's skills would name some that the message does not load.
  if (local) return loaded?.account === account ? loaded.skills : undefined;
  return noSkills ? undefined : accountSkills;
}
