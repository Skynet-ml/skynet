"use client";

import { engineCall } from "@/features/local-engine";
import type { TextRules } from "@/features/local-engine/types";
import { Bone } from "@/shared/ui/skeleton";
import { PairedFields } from "@/shared/ui/paired-may";
import { useSavedRules } from "../hooks/use-saved-rules";
import { useTextModels } from "../hooks/use-text-models";
import { TEXT_RULES_CHANGED_EVENT } from "../lib/text-models";
import { FallbackModelRow } from "./ChatModelRow";
import { LoadFailed } from "./LoadFailed";
import { TextRulesRows } from "./TextRulesRows";

const read = () => engineCall<TextRules>("textGeneration", "rules");
const preview = (now: TextRules, change: Partial<TextRules>): TextRules => ({ ...now, ...change });
const save = async (change: Partial<TextRules>) => {
  const next = await engineCall<TextRules>("textGeneration", "changeRules", change);
  window.dispatchEvent(new Event(TEXT_RULES_CHANGED_EVENT));
  return next;
};

/** The rules for the texts of all projects. Nothing while the engine is off. */
export function TextRulesSetting() {
  const { shown, value, failed, refreshing, reload, change } = useSavedRules(read, preview, save);
  const models = useTextModels();
  if (!shown) return null;
  if (failed) return <LoadFailed busy={refreshing} onRetry={() => void reload()} />;
  if (!value) return <Bone className="my-3 h-24 w-full" />;
  return (
    <>
      <PairedFields call="POST /local/engine/v1/models/setFallback">
        <FallbackModelRow source={models} />
      </PairedFields>
      <PairedFields call="POST /local/engine/v1/textGeneration/changeRules">
        <TextRulesRows rules={value} models={models} follows={null} onChange={change} />
      </PairedFields>
    </>
  );
}
