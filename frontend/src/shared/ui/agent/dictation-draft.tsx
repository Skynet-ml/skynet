"use client";

import * as React from "react";

import { cn } from "@/shared/lib/utils";

import type { LiveText } from "./live-transcription";

/** The draft with the words of the running take after it. Words that may still change are dim. */
export function DictationDraft({
  draft,
  live,
  placeholder,
  className,
}: {
  draft: string;
  live: LiveText;
  placeholder: string;
  className?: string;
}) {
  const boxRef = React.useRef<HTMLDivElement | null>(null);
  const before = draft.trimEnd();
  const final = live.final.trimStart();
  const partial = final ? live.partial : live.partial.trimStart();
  const words = final + partial;

  React.useLayoutEffect(() => {
    const box = boxRef.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [before, words]);

  return (
    <div
      ref={boxRef}
      dir="auto"
      className={cn(
        "composer-scroll block w-full overflow-y-auto text-sm leading-[20px] break-words whitespace-pre-wrap",
        className,
      )}
    >
      {before || words ? (
        <>
          {before}
          {before && words ? " " : ""}
          {final}
          <span className="text-muted-foreground">{partial}</span>
        </>
      ) : (
        <span className="text-muted-foreground">{placeholder}</span>
      )}
    </div>
  );
}
