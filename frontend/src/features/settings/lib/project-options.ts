import { folderName } from "@/features/agent-panel";

import { localProjects } from "../components/WorktreeSettings";

/** The projects of the user's local chats, for a menu. */
export async function projectOptions(): Promise<Array<{ value: string; label: string }>> {
  const paths = await localProjects();
  const names = paths.map(folderName);
  return paths.map((path, i) => ({
    value: path,
    // Two projects with one folder name need their full paths.
    label: names.filter((name) => name === names[i]).length > 1 ? path : names[i]!,
  }));
}
