"use client";

import { screenText } from "@/shared/lib/screen-texts";
import { ComposerModelMenu } from "@/shared/ui/agent";
import { PencilSimpleLine } from "@/shared/ui/icons";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import type { TextGenerationRowProps } from "../types";

const text = screenText("text_generation");

/** Which model writes chat titles, branch names and commit texts. */
export function TextGenerationRow({ menu, ...pick }: TextGenerationRowProps) {
  return (
    <SettingsRow icon={PencilSimpleLine} label={text("label")} description={text("description")}>
      {pick.value === null && menu.cliModels?.state === "loading" ? (
        <Bone className="h-6 w-40" />
      ) : (
        <ComposerModelMenu {...menu} {...pick} />
      )}
    </SettingsRow>
  );
}
