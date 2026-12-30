"use client";

import { useLayoutEffect, useState } from "react";
import { useToolNames } from "@/features/agent-panel";
import { BroadcastModeRow, coverPrivateText } from "@/features/broadcast-mode";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { AgentThread, ChatTranscript } from "@/shared/ui/agent";
import { Input } from "@/shared/ui/primitives/input";
import { PreviewFrame } from "../preview-frame";
import samples from "./broadcast-mode-sample.json";

export function BroadcastModePreview({ texts }: { texts: ScreenTexts }) {
  return (
    <PreviewFrame texts={texts} states={["ready", "loading"]}>
      {({ state, he }) => <Sample loading={state === "loading"} words={samples[he ? "he" : "en"]} />}
    </PreviewFrame>
  );
}

function Sample({ loading, words }: { loading: boolean; words: (typeof samples)["en"] }) {
  const toolNames = useToolNames(undefined);
  const [on, setOn] = useState(true);
  const [email, setEmail] = useState("demo@example.org");
  // While the choice loads, the page stays covered.
  useLayoutEffect(() => (on || loading ? coverPrivateText(document) : undefined), [on, loading]);
  return (
    <div className="mx-auto flex h-full max-w-3xl flex-col gap-4 p-4">
      <BroadcastModeRow on={loading ? null : on} onChange={setOn} />
      <Input
        aria-label={words.field}
        dir="ltr"
        value={email}
        onChange={(event) => setEmail(event.target.value)}
      />
      <AgentThread streaming={false} isEmpty={false} emptyState={null} scrollDeps={[]}>
        <ChatTranscript
          toolNames={toolNames}
          messages={[
            { role: "user", content: words.user },
            { role: "assistant", content: words.agent },
          ]}
          streaming={false}
          editAndResend={() => false}
          editable={false}
        />
      </AgentThread>
    </div>
  );
}
