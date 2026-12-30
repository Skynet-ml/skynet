"use client";

import { useEffect, useState } from "react";

import { WrappedEntry, type WrappedReport } from "@/features/wrapped";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { Gauge } from "@/shared/ui/icons";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { PreviewFrame, type PreviewState } from "../preview-frame";
import sample from "./wrapped-sample.json";

const HOUR = 3_600_000;
const NIGHT = new Date(2026, 9, 14, 22, 40).getTime();

const DAILY = Array.from({ length: 300 }, (_, i) => ({
  day: new Date(Date.UTC(2026, 1, 3 + i)).toISOString().slice(0, 10),
  prompts: Math.round(9 + i / 9 + 6 * Math.sin(i / 11) + 4 * Math.sin(i * 1.3)),
})).filter((_, i) => i % 7 !== 5);

const FULL: WrappedReport = {
  year: 2026,
  prompts: DAILY.reduce((sum, item) => sum + item.prompts, 0),
  chatsDone: 412,
  daily: DAILY,
  mainModels: [
    { model: "Opus 5.6", days: 141 },
    { model: "GPT-5.5", days: 74 },
    { model: "Sonnet 5.6", days: 31 },
    { model: "Kimi K2", days: 11 },
  ],
  spend: {
    since: "2026-02-03",
    totalUsd: 6184,
    models: [
      { model: "Opus 5.6", usd: 3910 },
      { model: "GPT-5.5", usd: 1422 },
      { model: "Sonnet 5.6", usd: 604 },
    ],
    restUsd: 248,
    peakDay: { day: "2026-09-22", usd: 131 },
  },
  handoffs: [
    { from: "Opus 5.6", to: "Sonnet 5.6", tasks: 318 },
    { from: "Opus 5.6", to: "GPT-5.5", tasks: 122 },
    { from: "GPT-5.5", to: "GPT-5.4 mini", tasks: 57 },
  ],
  hours: {
    prompts: [
      90, 41, 12, 3, 1, 1, 6, 48, 170, 390, 521, 480, 301, 352, 440, 498, 430, 372, 250, 201, 288,
      344, 301, 188,
    ],
    quiet: { from: 2, length: 5 },
  },
  peakAgents: 9,
  away: {
    start: NIGHT,
    end: NIGHT + 9 * HOUR,
    agentHours: 23,
    runs: [
      [0, 7.6],
      [0.2, 3.1],
      [0.4, 5.2],
      [2.8, 6.4],
      [4.9, 8.1],
      [6.1, 7.4],
    ].map(([a = 0, b = 0]) => ({ start: NIGHT + a * HOUR, end: NIGHT + b * HOUR })),
  },
  longestChat: {
    prompts: 214,
    days: [12, 41, 28, 6, 19, 50, 33, 9, 16].map((prompts, i) => ({
      day: `2026-06-${String(8 + i).padStart(2, "0")}`,
      prompts,
    })),
  },
  workday: { day: "2026-09-22", agentHours: 38, chats: [11, 9, 7, 6, 3, 2] },
  title: "absent_boss",
};

const SHORT: WrappedReport = {
  year: 2026,
  prompts: 64,
  chatsDone: 7,
  daily: [
    { day: "2026-11-27", prompts: 30 },
    { day: "2026-11-28", prompts: 34 },
  ],
  peakAgents: 3,
  title: "regular",
};

export function WrappedPreview({ texts }: { texts: ScreenTexts }) {
  return (
    <PreviewFrame
      texts={texts}
      cases={sample.cases}
      states={["ready", "loading", "failed", "empty", "long"]}
    >
      {({ state, current, he }) => (
        <Screen view={state} report={current === "short" ? SHORT : FULL} he={he} />
      )}
    </PreviewFrame>
  );
}

function sampleReport(view: PreviewState, report: WrappedReport): WrappedReport {
  if (view === "empty") return { ...SHORT, prompts: 6, chatsDone: 1 };
  if (view !== "long") return report;
  const long = (name: string) => `${name} with a very long model name from a custom provider`;
  return {
    ...report,
    prompts: 1_284_310,
    mainModels: report.mainModels?.map((item) => ({ ...item, model: long(item.model) })),
    handoffs: report.handoffs?.map((item) => ({ ...item, from: long(item.from) })),
  };
}

function Screen({ view, report, he }: { view: PreviewState; report: WrappedReport; he: boolean }) {
  const [retrying, setRetrying] = useState(false);
  const [fixed, setFixed] = useState(false);
  useEffect(() => {
    if (!retrying) return undefined;
    const timer = window.setTimeout(() => {
      setRetrying(false);
      setFixed(true);
    }, 700);
    return () => window.clearTimeout(timer);
  }, [retrying]);
  const failed = view === "failed" && !fixed;
  return (
    <div className="mx-auto max-w-2xl p-4 md:p-8">
      <SettingsHeading icon={Gauge}>{sample.usage[he ? "he" : "en"]}</SettingsHeading>
      <WrappedEntry
        year={report.year}
        report={failed || view === "loading" ? null : sampleReport(view, report)}
        failed={failed}
        retrying={retrying}
        onRetry={() => setRetrying(true)}
      />
    </div>
  );
}
