"use client";

import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { ChatText, Folder, GitPullRequest, Robot } from "@/shared/ui/icons";
import { InfoRows, type InfoRow } from "@/shared/ui/info-rows";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { PROMPT_LINK_MAX } from "../prompt-link";
import type { LinkedPrompt, LinkTarget, PromptLinkError } from "../types";
import { RememberApp } from "./RememberApp";

const WIDTH = "w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg";

function bodyOf(target: LinkTarget) {
  if (target.kind === "checkout") return msg("prompt_links.body_checkout");
  if (target.kind === "new") return msg("prompt_links.body");
  return msg(target.text ? "prompt_links.body_chat" : "prompt_links.body_open_chat");
}

function rowsOf({ repo, cli, model, pull, chat }: LinkedPrompt, target: LinkTarget): InfoRow[] {
  const rows: InfoRow[] = [];
  if (pull)
    rows.push({ icon: GitPullRequest, label: msg("prompt_links.pull"), value: pull.name, dir: "ltr" });
  if (target.kind === "chat")
    rows.push({ icon: ChatText, label: msg("prompt_links.chat"), value: target.title });
  // The hosted site cannot know the title.
  else if (chat) rows.push({ icon: ChatText, label: msg("prompt_links.chat"), value: chat, dir: "ltr" });
  if (rows.length) return rows;
  const names = [cli, model].filter(Boolean).join(" · ");
  return [
    {
      icon: Folder,
      label: msg("prompt_links.repo"),
      value: repo ?? msg("prompt_links.no_repo"),
      dir: repo ? "ltr" : undefined,
    },
    ...(names ? [{ icon: Robot, label: msg("prompt_links.model"), value: names, dir: "ltr" as const }] : []),
  ];
}

/** What the user sees after opening a prompt link: the whole text, before it becomes a draft. */
export function PromptLinkDialog({
  open,
  prompt,
  target,
  hasDraft,
  busy = false,
  opened = false,
  inApp = false,
  onOpenChange,
  onUse,
}: {
  open: boolean;
  prompt: LinkedPrompt;
  target: LinkTarget;
  /** The chat already has a draft, which the linked text replaces. */
  hasDraft: boolean;
  /** The chat opens now. */
  busy?: boolean;
  /** The user already opened the app from this page. */
  opened?: boolean;
  /** The prompt opens in the desktop app, not here. */
  inApp?: boolean;
  onOpenChange: (open: boolean) => void;
  /** Put the text in the draft. This never sends it. */
  onUse: () => void;
}) {
  const action = inApp
    ? "prompt_links.open_app"
    : !target.text
      ? "prompt_links.open_chat"
      : hasDraft
        ? "prompt_links.replace"
        : "prompt_links.use";
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className={WIDTH}>
        <DialogTitleRow
          title={msg(prompt.pull ? "prompt_links.title_pull" : "prompt_links.title")}
          description={inApp ? msg("prompt_links.app_body") : bodyOf(target)}
        />
        {target.text && (
          <p
            dir="auto"
            tabIndex={0}
            className="max-h-56 overflow-y-auto border border-border/60 bg-muted/30 p-3 text-start text-sm whitespace-pre-wrap [overflow-wrap:anywhere]"
          >
            {target.text}
          </p>
        )}
        <InfoRows rows={rowsOf(prompt, target)} className="text-sm" />
        {prompt.hidden > 0 && (
          <InlineWarningRow message={msg("prompt_links.hidden", { count: prompt.hidden })} />
        )}
        {hasDraft && <InlineWarningRow message={msg("prompt_links.has_draft")} />}
        {inApp && <RememberApp opened={opened} />}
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
          <Button type="button" disabled={busy} onClick={onUse}>
            {msg(action)}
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
