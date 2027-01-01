"use client";

import * as React from "react";

import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { Segmented } from "@/shared/ui/segmented";
import { CountPill } from "@/shared/ui/count-badge";
import { text } from "../text";
import type { Verdict } from "../types";

/** The verdict, the summary and the line comments go out together. */
export function ReviewButton({
  verdicts,
  pending,
  open,
  onOpenChange: setOpen,
  onSubmit,
}: {
  verdicts: Verdict[];
  pending: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** False when the host did not take the review, so the words stay. */
  onSubmit: (verdict: Verdict, body: string) => Promise<boolean>;
}) {
  const [verdict, setVerdict] = React.useState<Verdict>(verdicts[0] ?? "comment");
  const [body, setBody] = React.useState("");
  const [sending, setSending] = React.useState(false);
  // An approval needs no words. The other verdicts need a reason or a line comment.
  const ready = verdict === "approve" || Boolean(body.trim()) || pending > 0;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button type="button" variant="secondary" size="sm">
          {text("review")}
          {pending > 0 && <CountPill active>{pending}</CountPill>}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="flex w-96 max-w-[calc(100vw-1rem)] flex-col gap-3 p-3">
        <Segmented
          size="sm"
          label={text("review")}
          value={verdict}
          onChange={setVerdict}
          options={verdicts.map((value) => ({ value, label: text(`verdict_${value}`) }))}
        />
        <Textarea
          dir="auto"
          rows={4}
          value={body}
          aria-label={text("review_body")}
          placeholder={text("review_body")}
          className="text-sm"
          onChange={(event) => setBody(event.target.value)}
        />
        <div className="flex items-center gap-3">
          <p className="min-w-0 flex-1 text-xs text-muted-foreground">
            {pending ? text("review_pending", { n: pending }) : text("review_no_pending")}
          </p>
          <Button
            type="button"
            size="sm"
            disabled={!ready || sending}
            onClick={() => {
              setSending(true);
              void onSubmit(verdict, body.trim()).then((sent) => {
                setSending(false);
                if (!sent) return;
                setBody("");
                setOpen(false);
              });
            }}
          >
            {text("review_submit")}
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}
