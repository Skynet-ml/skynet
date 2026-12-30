"use client";

import { useState, type ReactNode } from "react";
import { useToolNames } from "@/features/agent-panel";
import { AgentThread, ChatTranscript, Composer } from "@/shared/ui/agent";
import type { MediaAttachment } from "@/shared/ui/agent/media-attachments";
import { DotsThree, FileText, Plus } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Segmented } from "@/shared/ui/segmented";
import type samples from "./chat-actions-sample.json";

export type Words = typeof samples.en;

/** A sample menu of the shared dropdown parts, for a place that the real app opens. */
export function SampleMenu({
  label,
  icon: Icon = DotsThree,
  children,
}: {
  label: string;
  icon?: typeof DotsThree;
  children: ReactNode;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="ghost" size="icon-sm" aria-label={label}>
          <Icon className="size-4" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">{children}</DropdownMenuContent>
    </DropdownMenu>
  );
}

/** The add menu of the composer, with the rows of the features in it. */
export function AddMenu({ words, children }: { words: Words; children: ReactNode }) {
  return (
    <SampleMenu label={words.add} icon={Plus}>
      <DropdownMenuItem>
        <FileText className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
        {words.attach}
      </DropdownMenuItem>
      {children}
    </SampleMenu>
  );
}

/** Switches a sample between its cases. It is not part of the feature. */
export function SampleSwitch<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label?: string;
  value: T;
  options: Array<{ value: T; label: string }>;
  onChange: (value: T) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-3 border-b border-border/40 px-4 py-1.5 text-sm">
      {label && <span className="text-muted-foreground">{label}</span>}
      <Segmented size="sm" label={label} value={value} onChange={onChange} options={options} />
    </div>
  );
}

export function SampleChat({
  words,
  header,
  afterReply,
  aboveComposer,
  barStart,
  media,
  draft,
  onDraft,
}: {
  words: Words;
  /** The actions of the chat's title row; no title row without them. */
  header?: ReactNode;
  afterReply?: ReactNode;
  aboveComposer?: ReactNode;
  barStart?: ReactNode;
  media?: { items: MediaAttachment[]; onRemove: (id: string) => void };
  draft?: string;
  onDraft?: (text: string) => void;
}) {
  const toolNames = useToolNames(undefined);
  const [own, setOwn] = useState("");
  const value = draft ?? own;
  const change = onDraft ?? setOwn;
  return (
    <section className="flex min-h-0 min-w-0 flex-1 flex-col">
      {header && (
        <header className="flex h-11 shrink-0 items-center gap-1 border-b border-border/40 px-4">
          <span className="min-w-0 truncate text-sm font-medium">{words.title}</span>
          {header}
        </header>
      )}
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
          renderAfterContent={() => afterReply}
        />
      </AgentThread>
      {aboveComposer && <div className="px-4 pb-2">{aboveComposer}</div>}
      <Composer
        value={value}
        onChange={change}
        onSubmit={() => change("")}
        placeholder=""
        streaming={false}
        attachments={false}
        dictation={false}
        barStart={barStart}
        media={media}
      />
    </section>
  );
}
