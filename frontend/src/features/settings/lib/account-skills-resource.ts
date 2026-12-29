import { prefetchResource } from "@/shared/hooks/use-cached-resource";
import { ACCOUNT_SKILLS_KEY } from "@/shared/lib/account-skills";
import { listAccountSkills } from "@/shared/lib/api";

import { timedRead } from "@/shared/hooks/use-first-load-wait";

export const readAccountSkills = timedRead(ACCOUNT_SKILLS_KEY, listAccountSkills);

/** Start the read before the tab opens, so the tab shows the skills at once. */
export function prefetchAccountSkills(): void {
  void prefetchResource(ACCOUNT_SKILLS_KEY, readAccountSkills).catch(() => undefined);
}
