import * as React from "react";

import type { SkillMention } from "./file-mentions";

/** The installed skills: a sent `$name` of one shows as a skill token, like in the composer. */
export const SkillsContext = React.createContext<readonly SkillMention[]>([]);
