import * as React from "react";

import { engineCall, useEngineRead } from "@/features/local-engine";

/** Each skill that a project switches by itself: true is on there, false is off there. */
type FolderSkills = Record<string, boolean>;

const key = (name: string) => name.toLowerCase();

/** The skill switches of one project, which win over the general ones. `folder` is null while no project is picked. */
export function useFolderSkills(folder: string | null) {
  const read = React.useCallback(
    async () => ({
      folder,
      own: folder === null ? {} : await engineCall<FolderSkills>("skills", "ofFolder", folder),
    }),
    [folder],
  );
  const { data, failed, refreshing, reload } = useEngineRead(read);
  const [saved, setSaved] = React.useState<typeof data>(null);
  React.useEffect(() => setSaved(null), [data]);
  // The last answer can still be the one of the project that was picked before.
  const answer = [saved, data].find((one) => one?.folder === folder);
  const own = React.useMemo(
    () => answer && new Map(Object.entries(answer.own).map(([name, on]) => [key(name), on])),
    [answer],
  );
  return {
    waits: !own,
    failed: failed && !own,
    refreshing,
    reload,
    /** The project's own choice, or undefined when it follows the general one. */
    choice: (name: string) => own?.get(key(name)),
    /** Null follows the general switch again. */
    async set(name: string, on: boolean | null): Promise<void> {
      const next = await engineCall<FolderSkills>("skills", "setOfFolder", { folder, name, on });
      setSaved({ folder, own: next });
    },
  };
}
