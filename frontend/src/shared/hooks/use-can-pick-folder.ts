import * as React from "react";

import { canPickFolder } from "@/shared/lib/page-folder-picker";

const never = () => () => {};

/** `canPickFolder` for a component. The server does not know it while it renders, so the first render says no. */
export const useCanPickFolder = (): boolean => React.useSyncExternalStore(never, canPickFolder, () => false);
