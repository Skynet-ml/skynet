"use client";

import { screenText } from "@/shared/lib/screen-texts";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Folder, Robot } from "@/shared/ui/icons";
import { InfoRows, type InfoRow } from "@/shared/ui/info-rows";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { PROMPT_LINK_MAX } from "../prompt-link";
import type { LinkedPrompt, PromptLinkError } from "../types";

const WIDTH = "w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg";

/** What the user sees after opening a prompt link: the whole text, before it becomes a draft. */
export function PromptLinkDialog({
  open,
  prompt,
  hasDraft,
  onOpenChange,
  onUse,
}: {
  open: boolean;
  prompt: LinkedPrompt;
  /** The chat already has a draft, which the linked text replaces. */
  hasDraft: boolean;
  onOpenChange: (open: boolean) => void;
  /** Put the text in the draft. This never sends it. */
  onUse: () => void;
}) {
  const text = screenText("prompt_links");
  const model = [prompt.cli, prompt.model].filter(Boolean).join(" · ");
  const rows: InfoRow[] = [
    {
      icon: Folder,
      label: text("repo"),
      value: prompt.repo ?? text("no_repo"),
      dir: prompt.repo ? "ltr" : undefined,
    },
    ...(model ? [{ icon: Robot, label: text("model"), value: model, dir: "ltr" as const }] : []),
  ];
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className={WIDTH}>
        <DialogTitleRow title={text("title")} description={text("body")} />
        <p
          dir="auto"
          tabIndex={0}
          className="max-h-56 overflow-y-auto border border-border/60 bg-muted/30 p-3 text-start text-sm whitespace-pre-wrap [overflow-wrap:anywhere]"
        >
          {prompt.text}
        </p>
        <InfoRows rows={rows} className="text-sm" />
        {prompt.hidden > 0 && (
          <InlineWarningRow message={text("hidden", { count: prompt.hidden })} />
        )}
        {hasDraft && <InlineWarningRow message={text("has_draft")} />}
        <DialogFooter>
          <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
            {text("cancel")}
          </Button>
          <Button type="button" onClick={onUse}>
            {text(hasDraft ? "replace" : "use")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** A link that the app did not open, and why. */
export function PromptLinkErrorDialog({
  error,
  onClose,
}: {
  error: PromptLinkError | null;
  onClose: () => void;
}) {
  const text = screenText("prompt_links");
  return (
    <Dialog open={error !== null} onOpenChange={onClose}>
      <DialogContent className={WIDTH}>
        <DialogTitleRow
          title={text("error_title")}
          description={error && text(`error_${error}`, { max: PROMPT_LINK_MAX })}
        />
        <DialogFooter>
          <Button type="button" className="col-span-full" onClick={onClose}>
            {text("close")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
