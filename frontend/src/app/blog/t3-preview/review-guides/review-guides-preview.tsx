"use client";

import { useState } from "react";
import type { DraftComment } from "@/features/pull-requests";
import { ReviewGuideSettings } from "@/features/review-guides";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import type { CatalogModel } from "@/shared/types/api";
import { ComposerModelMenu } from "@/shared/ui/agent";
import { PreviewFrame } from "../preview-frame";
import { sampleDetail, samplePulls } from "../pull-requests/pull-requests-sample";
import pullWords from "../pull-requests/pull-requests-sample.json";
import cases from "./review-guides-cases.json";
import { useSampleGuides, type GuideCase } from "./sample-guides";

const model = (value: string, label: string): CatalogModel => ({
  value,
  label,
  display_name: label,
  provider: value.split("/")[0] ?? "",
  supports_thinking: true,
  reasoning_efforts: ["low", "medium", "high"],
  default_reasoning_effort: "medium",
  supports_vision: true,
  available: true,
  featured: true,
});
const MODELS = [
  model("claude-code/opus", "Opus 5.6"),
  model("claude-code/haiku", "Haiku 5.5"),
  model("codex-cli/gpt-5.5", "GPT-5.5"),
];

/** The Guide tab alone, and its settings. The pull requests preview shows it in its place. */
export function ReviewGuidesPreview({ texts, now }: { texts: ScreenTexts; now: number }) {
  return (
    <PreviewFrame texts={texts} cases={cases}>
      {({ current, he }) =>
        current === "settings" ? (
          <SampleSettings />
        ) : (
          <SampleGuide he={he} now={now} start={current as GuideCase} />
        )
      }
    </PreviewFrame>
  );
}

function SampleGuide({ he, now, start }: { he: boolean; now: number; start: GuideCase }) {
  const guide = useSampleGuides(he, now, () => start);
  const [drafts, setDrafts] = useState<DraftComment[]>([]);
  const words = pullWords[he ? "he" : "en"];
  const pull = samplePulls(words, now, false)[1];
  if (!pull) return null;
  return (
    <div className="@container flex h-full min-h-0 flex-col">
      {guide({
        pull,
        detail: sampleDetail(words, pull, now),
        drafts,
        setDrafts,
        openReview: () => {},
      })}
    </div>
  );
}

function SampleSettings() {
  const [on, setOn] = useState(true);
  const [instructions, setInstructions] = useState("");
  const [value, setValue] = useState<string | null>("claude-code/opus");
  const [effort, setEffort] = useState<string | null>("medium");
  return (
    <div className="mx-auto max-w-2xl px-4 py-8">
      <ReviewGuideSettings
        on={on}
        onToggle={setOn}
        modelMenu={
          <ComposerModelMenu
            models={MODELS}
            allModels={MODELS}
            side="local"
            value={value}
            onChange={setValue}
            effort={effort}
            onEffortChange={setEffort}
          />
        }
        instructions={instructions}
        onInstructions={setInstructions}
      />
    </div>
  );
}
