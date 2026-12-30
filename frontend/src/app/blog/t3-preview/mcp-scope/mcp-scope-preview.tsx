"use client";

import { useEffect, useState } from "react";
import { toast } from "react-toastify";

import { McpScopeButton, type McpOverrides, type McpServer } from "@/features/mcp-scope";
import { useToolNames } from "@/features/agent-panel";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { AgentThread, ChatTranscript, Composer } from "@/shared/ui/agent";
import { PreviewFrame, type PreviewState } from "../preview-frame";
import sample from "./mcp-scope-sample.json";

const SERVERS: McpServer[] = [
  { name: "GitHub", on: true },
  { name: "Playwright", on: true },
  { name: "Postgres", on: false },
  { name: "Figma", on: false },
];
const LONG: McpServer[] = [
  { name: "internal-documentation-search-for-the-design-and-research-teams", on: true },
  ...SERVERS,
  ...Array.from({ length: 12 }, (_, i) => ({ name: `custom-server-${i + 1}`, on: i % 3 === 0 })),
];

export function McpScopePreview({ texts }: { texts: ScreenTexts }) {
  return (
    <PreviewFrame
      texts={texts}
      cases={sample.cases}
      states={["ready", "loading", "failed", "empty", "long"]}
    >
      {({ state, current, he }) => (
        <Screen
          view={state}
          inFolder={current === "folder"}
          words={sample[he ? "he" : "en"]}
          toastText={sample.toast[he ? "he" : "en"]}
        />
      )}
    </PreviewFrame>
  );
}

function Screen({
  view,
  inFolder,
  words,
  toastText,
}: {
  view: PreviewState;
  inFolder: boolean;
  words: (typeof sample)["en"];
  toastText: string;
}) {
  const toolNames = useToolNames(undefined);
  const [draft, setDraft] = useState("");
  const [overrides, setOverrides] = useState<{ chat: McpOverrides; folder: McpOverrides }>({
    chat: { Playwright: false },
    folder: { Postgres: true },
  });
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
  const servers = view === "long" ? LONG : view === "empty" ? [] : SERVERS;
  return (
    <div className="mx-auto flex h-full max-w-3xl flex-col">
      <AgentThread streaming={false} isEmpty={false} emptyState={null} scrollDeps={[]}>
        <ChatTranscript
          toolNames={toolNames}
          messages={[
            { role: "user", content: words.ask },
            { role: "assistant", content: words.reply },
          ]}
          streaming={false}
          editAndResend={() => false}
          editable={false}
        />
      </AgentThread>
      <Composer
        value={draft}
        onChange={setDraft}
        onSubmit={() => setDraft("")}
        placeholder=""
        streaming={false}
        attachments={false}
        dictation={false}
        barStart={
          <McpScopeButton
            servers={failed || view === "loading" ? null : servers}
            chat={overrides.chat}
            folder={
              inFolder
                ? {
                    name:
                      view === "long"
                        ? `~/work/${"very-long-folder-name/".repeat(4)}app`
                        : "~/work/app",
                    overrides: overrides.folder,
                  }
                : null
            }
            failed={failed}
            retrying={retrying}
            onRetry={() => setRetrying(true)}
            onChange={(scope, next) => setOverrides((now) => ({ ...now, [scope]: next }))}
            onOpenSettings={() => toast.info(toastText)}
          />
        }
      />
    </div>
  );
}
