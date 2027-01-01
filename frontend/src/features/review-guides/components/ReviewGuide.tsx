"use client";

import * as React from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Disclosure } from "@/shared/ui/disclosure";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  ArrowsClockwise,
  BookOpenText,
  CaretDown,
  CaretLeft,
  CaretRight,
  CheckCircle,
  Eye,
  WarningCircle,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { IconAction, Markdown, WriteBox } from "@/shared/ui/repo-item";
import { Spinner } from "@/shared/ui/spinner";
import { guideView } from "../tour";
import type {
  Guide,
  GuideDraft,
  GuideFile,
  GuideProgress,
  GuideQuestion,
  GuideRun,
  GuideStop,
  SetGuideDrafts,
} from "../types";
import { Excerpt, StopFile } from "./GuideCode";


export interface ReviewGuideProps {
  guide: Guide | null;
  run: GuideRun | null;
  /** The newest commit of the pull request. */
  head: string;
  files: GuideFile[];
  /** The name of the CLI that writes the next guide. */
  writer: string;
  progress: GuideProgress;
  onProgress: (next: GuideProgress) => void;
  drafts: GuideDraft[];
  setDrafts: SetGuideDrafts;
  onWrite?: () => void;
  /** False when no chat opened, so the words stay. */
  onAsk?: (question: GuideQuestion) => Promise<boolean>;
  onSettings: () => void;
  /** Opens the review box; absent when the user cannot review. */
  onReview?: () => void;
}

/** The Guide tab: a tour of the change, in the order that explains it best. */
export function ReviewGuide(props: ReviewGuideProps) {
  const { guide, run, head, writer, onWrite, onSettings } = props;
  const view = guideView(guide, run, head);
  const settings = (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      className="text-muted-foreground"
      onClick={onSettings}
    >
      {msg("review_guides.settings")}
    </Button>
  );

  if (guide?.stops.length)
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <GuideNotice view={view} onWrite={onWrite} />
        <Tour {...props} guide={guide} canRewrite={!view.running && !view.stale && !view.failed} />
      </div>
    );
  if (view.running && run?.status === "running")
    return (
      <div role="status" className="mx-auto flex w-full max-w-md flex-col gap-3 px-4 py-14">
        <p className="flex items-center gap-2.5 text-sm font-medium">
          <Spinner now size="sm" className="shrink-0 text-muted-foreground" />
          {msg("review_guides.writing", { writer })}
        </p>
        {run.activity && (
          <p dir="auto" className="truncate text-sm text-muted-foreground">
            {run.activity}
          </p>
        )}
        <p className="text-sm text-pretty text-muted-foreground">
          {msg("review_guides.writing_more", { ago: formatRelativeTime(run.startedAt) })}
        </p>
      </div>
    );
  if (view.failed && run?.status === "failed")
    return (
      <EmptyState
        variant="compact"
        icon={WarningCircle}
        title={msg("review_guides.failed")}
        description={msg("review_guides.failed_more", { writer })}
        action={onWrite && { label: msg("review_guides.retry"), onClick: onWrite }}
      >
        <div className="flex w-full max-w-md flex-col items-center gap-2">
          {settings}
          <Details detail={run.detail} />
        </div>
      </EmptyState>
    );
  return (
    <EmptyState
      variant="compact"
      icon={BookOpenText}
      title={msg("review_guides.none")}
      description={msg("review_guides.none_more", { writer })}
      action={onWrite && { label: msg("review_guides.write"), onClick: onWrite }}
    >
      {settings}
    </EmptyState>
  );
}

function Details({ detail }: { detail: string }) {
  const [open, setOpen] = React.useState(false);
  const id = React.useId();
  return (
    <Disclosure id={id} label={msg("review_guides.details")} open={open} onOpenChange={setOpen}>
      <pre
        dir="ltr"
        className="max-h-48 overflow-auto bg-muted/50 p-3 text-start text-xs whitespace-pre-wrap"
      >
        {detail}
      </pre>
    </Disclosure>
  );
}

/** What is wrong with the guide on screen, or what happens to it now. */
function GuideNotice({
  view,
  onWrite,
}: {
  view: ReturnType<typeof guideView>;
  onWrite?: () => void;
}) {
  if (!view.running && !view.failed && !view.stale) return null;
  return (
    <div
      role="status"
      className="flex min-h-10 shrink-0 items-center gap-2.5 border-b border-border/70 bg-muted/50 px-4 py-1.5 text-sm"
    >
      {view.running && <Spinner now size="xs" className="shrink-0" />}
      <span className="flex-1">
        {msg(view.running ? "review_guides.rewriting" : view.failed ? "review_guides.rewrite_failed" : "review_guides.stale")}
      </span>
      {!view.running && onWrite && (
        <Button type="button" variant="ghost" size="xs" onClick={onWrite}>
          {msg(view.failed ? "review_guides.retry" : "review_guides.rewrite")}
        </Button>
      )}
    </div>
  );
}

const typing = (target: EventTarget | null) =>
  target instanceof HTMLElement &&
  (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));

function Tour({
  guide,
  files,
  progress,
  onProgress,
  drafts,
  setDrafts,
  onWrite,
  onAsk,
  onReview,
  canRewrite,
}: ReviewGuideProps & { guide: Guide; canRewrite: boolean }) {
  const { stops } = guide;
  // A rewritten guide can be shorter than the one the user was reading.
  const at = Math.min(progress.at, stops.length - 1);
  const stop = stops[at] as GuideStop;
  const next = stops[at + 1];
  const page = React.useRef<HTMLDivElement>(null);

  const go = (to: number) => {
    if (to < 0 || to >= stops.length || to === at) return;
    const passed = to > at && !progress.read.includes(stop.id);
    onProgress({ at: to, read: passed ? [...progress.read, stop.id] : progress.read });
    page.current?.scrollTo({ top: 0 });
  };
  const finish = () => {
    if (!progress.read.includes(stop.id)) onProgress({ at, read: [...progress.read, stop.id] });
    onReview?.();
  };

  const move = React.useEffectEvent((event: KeyboardEvent) => {
    if (event.metaKey || event.ctrlKey || event.altKey || typing(event.target)) return;
    if (event.key === "j") go(at + 1);
    else if (event.key === "k") go(at - 1);
  });
  React.useEffect(() => {
    const listen = (event: KeyboardEvent) => move(event);
    window.addEventListener("keydown", listen);
    return () => window.removeEventListener("keydown", listen);
  }, []);

  const place = msg("review_guides.place", { n: at + 1, total: stops.length });
  return (
    <div className="flex min-h-0 flex-1">
      <nav
        aria-label={msg("review_guides.stops")}
        className="hidden w-60 shrink-0 flex-col overflow-y-auto border-e border-border/60 @3xl:flex"
      >
        <p className="px-4 pt-3.5 pb-2 text-xs text-muted-foreground tabular-nums">
          {msg("review_guides.read_count", { n: progress.read.length, total: stops.length })}
        </p>
        <ol>
          {stops.map((each, n) => (
            <li key={each.id}>
              <button
                type="button"
                aria-current={n === at ? "step" : undefined}
                onClick={() => go(n)}
                className="flex w-full cursor-pointer gap-2.5 px-4 py-2 text-start transition-colors hover:bg-accent/55 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring aria-[current]:bg-accent"
              >
                <StopLabel stop={each} n={n} read={progress.read.includes(each.id)} />
              </button>
            </li>
          ))}
        </ol>
      </nav>
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex min-h-11 shrink-0 items-center gap-2 border-b border-border/60 px-4 text-xs">
          <span className="hidden tabular-nums @3xl:inline">{place}</span>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="-ms-2 tabular-nums max-lg:min-h-11 @3xl:hidden"
              >
                {place}
                <CaretDown />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" className="w-72 max-w-[calc(100vw-2rem)]">
              {stops.map((each, n) => (
                <DropdownMenuItem
                  key={each.id}
                  aria-current={n === at ? "step" : undefined}
                  className="items-start gap-2.5 aria-[current]:bg-accent"
                  onSelect={() => go(n)}
                >
                  <StopLabel stop={each} n={n} read={progress.read.includes(each.id)} />
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
          <span className="invisible min-w-0 flex-1 truncate text-muted-foreground @md:visible">
            {msg("review_guides.written", { writer: guide.writer, ago: formatRelativeTime(guide.writtenAt) })}
          </span>
          {canRewrite && onWrite && (
            <IconAction label={msg("review_guides.rewrite")} icon={ArrowsClockwise} onClick={onWrite} />
          )}
          <IconAction
            label={msg("review_guides.previous")}
            icon={CaretLeft}
            className="[&_svg]:rtl:-scale-x-100"
            disabled={at === 0}
            onClick={() => go(at - 1)}
          />
          <IconAction
            label={msg("review_guides.next")}
            icon={CaretRight}
            className="[&_svg]:rtl:-scale-x-100"
            disabled={!next}
            onClick={() => go(at + 1)}
          />
        </div>
        <div ref={page} className="min-h-0 flex-1 overflow-y-auto">
          <StopPage
            key={stop.id}
            stop={stop}
            files={files}
            drafts={drafts}
            setDrafts={setDrafts}
            onAsk={onAsk}
          />
          {(next || onReview) && (
            <div className="flex max-w-3xl justify-end px-4 pb-8 @3xl:px-6">
              {next ? (
                <Button
                  type="button"
                  variant="outline"
                  className="max-w-full max-lg:min-h-11"
                  onClick={() => go(at + 1)}
                >
                  <span className="truncate">{msg("review_guides.next_to", { title: next.title })}</span>
                </Button>
              ) : (
                <Button type="button" className="max-lg:min-h-11" onClick={finish}>
                  {msg("review_guides.finish")}
                </Button>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function StopLabel({ stop, n, read }: { stop: GuideStop; n: number; read: boolean }) {
  const paths = new Set([...stop.excerpts, ...stop.files].map((part) => part.path));
  return (
    <>
      <span className="flex h-5 w-4 shrink-0 items-center justify-center text-xs text-muted-foreground tabular-nums">
        {read ? (
          <CheckCircle
            role="img"
            aria-label={msg("review_guides.read")}
            className="size-4 text-muted-foreground"
          />
        ) : (
          n + 1
        )}
      </span>
      <span className="flex min-w-0 flex-col gap-0.5">
        <span dir="auto" className="text-sm leading-5 break-words">
          {stop.title}
        </span>
        <span className="flex flex-wrap gap-x-2 text-xs text-muted-foreground">
          {stop.attention && (
            <span className="inline-flex items-center gap-1 text-[var(--warning)]">
              <Eye aria-hidden className="size-3.5" />
              {msg("review_guides.look_closely")}
            </span>
          )}
          {!stop.attention &&
            msg(paths.size === 0 ? "review_guides.no_code" : paths.size === 1 ? "review_guides.one_file" : "review_guides.files", {
              n: paths.size,
            })}
        </span>
      </span>
    </>
  );
}

const PART = "text-sm! font-medium";

function StopPage({
  stop,
  files,
  drafts,
  setDrafts,
  onAsk,
}: {
  stop: GuideStop;
  files: GuideFile[];
  drafts: GuideDraft[];
  setDrafts: SetGuideDrafts;
  onAsk?: (question: GuideQuestion) => Promise<boolean>;
}) {
  const fileOf = (path: string) => files.find((file) => file.path === path);
  const paths = new Set([...stop.excerpts, ...stop.files].map((part) => part.path));
  const own = drafts.filter((draft) => paths.has(draft.path));
  const ask = onAsk && ((question: string) => onAsk({ stop, question, notes: [] }));
  return (
    <section className="flex max-w-3xl flex-col gap-6 px-4 py-5 @3xl:px-6">
      <div className="flex flex-col gap-2">
        <h3 dir="auto" className="text-base! font-semibold! break-words">
          {stop.title}
        </h3>
        <Markdown body={stop.summary} />
      </div>
      {stop.attention && (
        <div className="flex gap-2.5 bg-muted/60 px-4 py-3 text-sm">
          <Eye aria-hidden className="mt-0.5 size-4 shrink-0 text-[var(--warning)]" />
          <div className="flex min-w-0 flex-col gap-0.5">
            <p className="font-medium">{msg(`review_guides.attention_${stop.attention.kind}`)}</p>
            <p dir="auto" className="text-pretty">
              {stop.attention.note}
            </p>
          </div>
        </div>
      )}
      {stop.excerpts.map((excerpt, n) => (
        <Excerpt
          key={n}
          excerpt={excerpt}
          file={fileOf(excerpt.path)}
          drafts={drafts}
          setDrafts={setDrafts}
        />
      ))}
      {stop.notes.length > 0 && (
        <ul className="flex flex-col gap-3">
          {stop.notes.map((note, n) => (
            <li key={n} className="flex flex-col gap-0.5 text-sm">
              <p className="flex flex-wrap items-baseline gap-x-2">
                <bdi className="font-medium">{note.title}</bdi>
                <span className="text-xs text-muted-foreground tabular-nums">
                  {msg("review_guides.line", { n: note.line })}
                </span>
              </p>
              <p dir="auto" className="text-pretty text-muted-foreground">
                {note.body}
              </p>
            </li>
          ))}
        </ul>
      )}
      {own.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 bg-muted/60 px-4 py-2 text-sm">
          <span className="min-w-48 flex-1">
            {msg(own.length === 1 ? "review_guides.one_draft" : "review_guides.drafts", { n: own.length })}
          </span>
          {onAsk && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="max-lg:min-h-11"
              onClick={() => {
                void onAsk({ stop, question: null, notes: own }).then((asked) => {
                  if (asked) setDrafts((now) => now.filter((draft) => !own.includes(draft)));
                });
              }}
            >
              {msg("review_guides.ask_lines")}
            </Button>
          )}
        </div>
      )}
      {stop.files.length > 0 && (
        <div className="flex flex-col gap-2">
          <h4 className={PART}>{msg(stop.excerpts.length ? "review_guides.also" : "review_guides.files_here")}</h4>
          <ul className="border border-border/70">
            {stop.files.map((part) => (
              <StopFile
                key={part.path}
                path={part.path}
                note={part.note}
                file={fileOf(part.path)}
                drafts={drafts}
                setDrafts={setDrafts}
              />
            ))}
          </ul>
        </div>
      )}
      {ask && (
        <div className="flex flex-col gap-2">
          <h4 className={PART}>{msg("review_guides.ask_title")}</h4>
          {stop.questions.length > 0 && (
            <ul className="-mx-2 flex flex-col">
              {stop.questions.map((question) => (
                <li key={question}>
                  <button
                    type="button"
                    dir="auto"
                    onClick={() => void ask(question)}
                    className="w-full cursor-pointer px-2 py-1.5 text-start text-sm text-pretty text-muted-foreground transition-colors hover:bg-accent/55 hover:text-foreground focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring max-lg:min-h-11"
                  >
                    {question}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <WriteBox hint={msg("review_guides.ask_hint")} action={msg("review_guides.ask")} onSend={ask} />
        </div>
      )}
    </section>
  );
}
