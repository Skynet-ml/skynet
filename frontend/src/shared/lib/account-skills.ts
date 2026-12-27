import { prefetchResource } from "@/shared/hooks/use-cached-resource";
import { listAccountSkills } from "@/shared/lib/api";

/** One cached list for Settings → Skills and the composer, so a change in one shows in the other. */
export const ACCOUNT_SKILLS_KEY = "account:skills";

/** Start the read before the tab opens, so the tab shows the skills at once. */
export function prefetchAccountSkills(): void {
  void prefetchResource(ACCOUNT_SKILLS_KEY, listAccountSkills).catch(() => undefined);
}
