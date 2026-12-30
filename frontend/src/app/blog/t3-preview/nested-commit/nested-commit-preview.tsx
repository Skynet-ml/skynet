"use client";

import { useEffect, useState } from "react";

import {
  RepositoryCommitCard,
  type CommitRequest,
  type CommitRun,
  type RepositoryStatus,
} from "@/features/nested-commit";
import { useToolNames } from "@/features/agent-panel";
import type { ScreenTexts } from "@/shared/lib/screen-texts";
import { AgentThread, ChatTranscript, Composer } from "@/shared/ui/agent";
import { PreviewFrame, type PreviewState } from "../preview-frame";
import sample from "./nested-commit-sample.json";

const MAIN: RepositoryStatus = {
  path: "",
  branch: "feat/new-colors",
  hasRemote: true,
  ahead: 0,
  files: [
    { path: "src/app/page.tsx", added: 12, removed: 4 },
    { path: "src/app/theme.css", added: 3, removed: 3 },
  ],
};
const KIT: RepositoryStatus = {
  path: "packages/kit",
  submodule: true,
  branch: "main",
  defaultBranch: true,
  hasRemote: true,
  ahead: 0,
  files: [
    { path: "src/button.tsx", added: 18, removed: 7 },
    { path: "src/colors.ts", added: 5, removed: 5 },
    { path: "README.md", added: 2, removed: 0 },
  ],
};
const NOTES: RepositoryStatus = {
  path: "tools/notes",
  branch: "main",
  hasRemote: true,
  ahead: 2,
  files: [],
};

const HOOK = `src/button.tsx
  14:7  error  'color' is assigned but never used

1 problem (1 error)
pre-commit hook failed (exit code 1)`;

function repositoriesOf(view: PreviewState, current: string): RepositoryStatus[] {
  if (view === "empty") return [MAIN, KIT].map((item) => ({ ...item, files: [] }));
  if (view === "long")
    return [
      { ...MAIN, branch: "feature/a-very-long-branch-name-that-does-not-fit-on-one-line" },
      {
        ...KIT,
        path: "packages/shared/design-system/components/with-a-very-long-folder-name",
        files: Array.from({ length: 40 }, (_, i) => ({
          path: `src/components/navigation/primary-navigation-with-a-long-name-${i + 1}.tsx`,
          added: 1200 + i,
          removed: i,
        })),
      },
      ...Array.from({ length: 9 }, (_, i) => ({ ...NOTES, path: `plugins/plugin-${i + 1}` })),
    ];
  if (current === "one" || current === "rejected") return [{ ...MAIN, files: [] }, KIT];
  if (current === "detached")
    return [
      { ...MAIN, files: [] },
      { ...KIT, branch: null, defaultBranch: false },
    ];
  return [MAIN, KIT, NOTES];
}

export function NestedCommitPreview({ texts }: { texts: ScreenTexts }) {
  return (
    <PreviewFrame
      texts={texts}
      cases={sample.cases}
      states={["ready", "loading", "failed", "empty", "long"]}
    >
      {({ state, current, he }) => (
        <Screen view={state} current={current} words={sample[he ? "he" : "en"]} />
      )}
    </PreviewFrame>
  );
}

/** What the repositories look like after the action. */
function after(repositories: RepositoryStatus[], request: CommitRequest): RepositoryStatus[] {
  const done = repositories.find(({ path }) => path === request.repository);
  return repositories.map((item) => {
    if (item === done) {
      const files = item.files.filter(
        ({ path }) => request.step !== "push" && !request.files?.includes(path),
      );
      return {
        ...item,
        branch: request.newBranch ? "new-button-color" : item.branch,
        defaultBranch: request.newBranch ? false : item.defaultBranch,
        files,
        ahead: request.step === "commit" ? item.ahead + 1 : 0,
      };
    }
    // A commit in a submodule is a change of the main repository.
    if (item.path === "" && done?.submodule && request.step !== "push")
      return { ...item, files: [...item.files, { path: done.path, added: 1, removed: 1 }] };
    return item;
  });
}

function Screen({
  view,
  current,
  words,
}: {
  view: PreviewState;
  current: string;
  words: (typeof sample)["en"];
}) {
  const toolNames = useToolNames(undefined);
  const [draft, setDraft] = useState("");
  const [repositories, setRepositories] = useState(() => repositoriesOf(view, current));
  const [request, setRequest] = useState<CommitRequest | null>(null);
  const [run, setRun] = useState<CommitRun | null>(null);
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

  useEffect(() => {
    if (!request) return undefined;
    const { repository, step } = request;
    const push = window.setTimeout(() => {
      if (step === "commit_push" && current !== "rejected")
        setRun({ state: "working", repository, phase: "push" });
    }, 900);
    const end = window.setTimeout(() => {
      setRequest(null);
      if (current === "rejected") {
        setRun({ state: "failed", repository, output: HOOK });
        return;
      }
      setRepositories((now) => after(now, request));
      setRun({ state: "done", repository, step });
    }, 1800);
    return () => {
      window.clearTimeout(push);
      window.clearTimeout(end);
    };
  }, [request, current]);

  const failed = view === "failed" && !fixed;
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
      <RepositoryCommitCard
        repositories={failed || view === "loading" ? null : repositories}
        folder="app"
        run={run}
        failed={failed}
        retrying={retrying}
        onRetry={() => setRetrying(true)}
        onRun={(next) => {
          setRun({
            state: "working",
            repository: next.repository,
            phase: next.step === "push" ? "push" : "commit",
          });
          setRequest(next);
        }}
      />
      <Composer
        value={draft}
        onChange={setDraft}
        onSubmit={() => setDraft("")}
        placeholder=""
        streaming={false}
        attachments={false}
        dictation={false}
      />
    </div>
  );
}
