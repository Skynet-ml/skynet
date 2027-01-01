import type { ComponentProps } from "react";

import type { ComposerModelMenu } from "@/shared/ui/agent";

/** The model menu of the main chat, with its models and the state of the CLI list. */
export interface TextGenerationRowProps
  extends Pick<
    ComponentProps<typeof ComposerModelMenu>,
    "value" | "onChange" | "effort" | "onEffortChange"
  > {
  menu: Omit<
    ComponentProps<typeof ComposerModelMenu>,
    "value" | "onChange" | "effort" | "onEffortChange"
  >;
}
