"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import type { SkillMention } from "@/shared/ui/agent/file-mentions";

/**
 * The installed skills for the composer's "@" menu, as Codex lists them.
 * `folder` is the chat's local folder, whose project skills join the list. `account` is the
 * Claude Code account of the next message (`skillsAccount`); null gives no skills.
 * Hosted builds never call the route (it 404s there) and get undefined.
 */
export function useLocalSkills(folder: string | null, account: string | null): SkillMention[] | undefined {
  const local = isLocalMode();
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
  return local && loaded?.account === account ? loaded.skills : undefined;
}
