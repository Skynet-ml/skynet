"use client";

import { msg } from "@/shared/lib/messages";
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
  inApp = false,
  onOpenChange,
  onUse,
}: {
  open: boolean;
  prompt: LinkedPrompt;
  /** The chat already has a draft, which the linked text replaces. */
  hasDraft: boolean;
  /** The prompt opens in the desktop app, not here. */
  inApp?: boolean;
  onOpenChange: (open: boolean) => void;
  /** Put the text in the draft. This never sends it. */
  onUse: () => void;
}) {
  const model = [prompt.cli, prompt.model].filter(Boolean).join(" · ");
  const rows: InfoRow[] = [
    {
      icon: Folder,
      label: msg("prompt_links.repo"),
      value: prompt.repo ?? msg("prompt_links.no_repo"),
      dir: prompt.repo ? "ltr" : undefined,
    },
    ...(model ? [{ icon: Robot, label: msg("prompt_links.model"), value: model, dir: "ltr" as const }] : []),
  ];
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className={WIDTH}>
        <DialogTitleRow title={msg("prompt_links.title")} description={msg(inApp ? "prompt_links.app_body" : "prompt_links.body")} />
        <p
          dir="auto"
          tabIndex={0}
          className="max-h-56 overflow-y-auto border border-border/60 bg-muted/30 p-3 text-start text-sm whitespace-pre-wrap [overflow-wrap:anywhere]"
        >
          {prompt.text}
        </p>
        <InfoRows rows={rows} className="text-sm" />
        {prompt.hidden > 0 && (
          <InlineWarningRow message={msg("prompt_links.hidden", { count: prompt.hidden })} />
        )}
        {hasDraft && <InlineWarningRow message={msg("prompt_links.has_draft")} />}
        <DialogFooter>
          {inApp ? (
            <Button asChild variant="ghost">
              <a href="/download">{msg("prompt_links.get_app")}</a>
            </Button>
          ) : (
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
              {msg("prompt_links.cancel")}
            </Button>
          )}
          <Button type="button" onClick={onUse}>
            {msg(inApp ? "prompt_links.open_app" : hasDraft ? "prompt_links.replace" : "prompt_links.use")}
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
  return (
    <Dialog open={error !== null} onOpenChange={onClose}>
      <DialogContent className={WIDTH}>
        <DialogTitleRow
          title={msg("prompt_links.error_title")}
          description={error && msg(`prompt_links.error_${error}`, { max: PROMPT_LINK_MAX })}
        />
        <DialogFooter>
          <Button type="button" className="col-span-full" onClick={onClose}>
            {msg("prompt_links.close")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
