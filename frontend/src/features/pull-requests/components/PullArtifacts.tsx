"use client";

import * as React from "react";

import { Caret } from "@/features/submit/diff";
import { EmptyState } from "@/shared/ui/empty-state";
import { WarningCircle } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import { Segmented } from "@/shared/ui/segmented";
import { HostLink, ItemBones, Markdown } from "@/shared/ui/repo-item";
import { text } from "../text";
import type { PullActions } from "../types";

type Read = PullActions["artifacts"];
type Page = Awaited<ReturnType<Read>>;
type Artifact = Page["items"][number];

/** Reads one answer of the host, and again after a failure. */
function useAnswer<Of>(read: () => Promise<Of>) {
  const [answer, setAnswer] = React.useState<Of | "failed" | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  const first = React.useRef(read);
  React.useEffect(() => {
    let current = true;
    first.current().then(
      (value) => current && setAnswer(value),
      () => current && setAnswer("failed"),
    );
    return () => {
      current = false;
    };
  }, [attempt]);
  const retry = () => {
    setAnswer(null);
    setAttempt(attempt + 1);
  };
  return [answer, retry] as const;
}

function Failed({ onRetry }: { onRetry: () => void }) {
  return (
    <EmptyState
      variant="compact"
      icon={WarningCircle}
      title={text("artifacts_failed")}
      action={{ label: text("retry"), onClick: onRetry }}
    />
  );
}

function HtmlArtifact({ name, read }: { name: string; read: () => Promise<Page> }) {
  const [answer, retry] = useAnswer(read);
  // The page of the artifact runs only after the user asks for it.
  const [show, setShow] = React.useState<"source" | "preview">("source");
  if (answer === null)
    return <LoadingState name="pull-request-artifact" skeleton={<ItemBones />} />;
  if (answer === "failed" || !answer.html) return <Failed onRetry={retry} />;
  return (
    <div className="flex flex-col gap-2">
      <Segmented
        size="sm"
        label={name}
        value={show}
        onChange={setShow}
        className="w-56"
        options={[
          { value: "source", label: text("artifact_source") },
          { value: "preview", label: text("artifact_preview") },
        ]}
      />
      {show === "preview" ? (
        <iframe
          title={name}
          srcDoc={answer.html.preview}
          sandbox="allow-scripts"
          referrerPolicy="no-referrer"
          className="h-[60vh] w-full border border-border bg-white"
        />
      ) : (
        <pre dir="ltr" className="max-h-[60vh] overflow-auto bg-muted/50 p-3 text-start text-xs">
          {answer.html.source}
        </pre>
      )}
    </div>
  );
}

function ArtifactRow({
  artifact,
  url,
  read,
}: {
  artifact: Artifact;
  url: string;
  read: (html: { number: number; at: string }) => Promise<Page>;
}) {
  const [open, setOpen] = React.useState(false);
  const { number, name, author, markdown, htmlAt } = artifact;
  return (
    <li className="border-b border-border/70">
      <div className="flex items-center pe-2 hover:bg-accent">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex min-h-10 min-w-0 flex-1 cursor-pointer items-center gap-2 ps-4 pe-2 text-start text-sm"
        >
          <Caret open={open} />
          <bdi className="min-w-0 flex-1 truncate">{name}</bdi>
          <bdi className="shrink-0 text-xs text-muted-foreground">{author}</bdi>
        </button>
        <HostLink label={text("open_host")} url={`${url}/artifacts/${number}`} />
      </div>
      {open && (
        <div className="px-4 py-3">
          {htmlAt !== null ? (
            <HtmlArtifact name={name} read={() => read({ number, at: htmlAt })} />
          ) : markdown ? (
            <Markdown body={markdown} />
          ) : (
            <p className="text-sm text-muted-foreground">{text("artifact_no_view")}</p>
          )}
        </div>
      )}
    </li>
  );
}

function ArtifactPage({
  page,
  url,
  read,
  onPage,
}: {
  page: number;
  url: string;
  read: Read;
  onPage: (page: number) => void;
}) {
  const [answer, retry] = useAnswer(() => read(page));
  if (answer === null) return <LoadingState name="pull-request-artifacts" skeleton={<ItemBones />} />;
  if (answer === "failed") return <Failed onRetry={retry} />;
  return (
    <>
      {answer.items.length ? (
        <ul>
          {answer.items.map((artifact) => (
            <ArtifactRow
              key={artifact.number}
              artifact={artifact}
              url={url}
              read={(html) => read(page, html)}
            />
          ))}
        </ul>
      ) : (
        <EmptyState variant="compact" title={text("artifacts_empty")} />
      )}
      {(page > 1 || answer.more) && (
        <div className="flex justify-end gap-2 px-4 py-3">
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={page === 1}
            onClick={() => onPage(page - 1)}
          >
            {text("previous")}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={!answer.more}
            onClick={() => onPage(page + 1)}
          >
            {text("next")}
          </Button>
        </div>
      )}
    </>
  );
}

/** The files that the checks made for the current commit. Give it a key per commit. */
export function PullArtifacts({ url, read }: { url: string; read: Read }) {
  const [page, setPage] = React.useState(1);
  return <ArtifactPage key={page} page={page} url={url} read={read} onPage={setPage} />;
}
