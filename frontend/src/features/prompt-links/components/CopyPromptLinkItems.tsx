"use client";

import { msg } from "@/shared/lib/messages";
import { LinkSimple } from "@/shared/ui/icons";
import { DropdownMenuItem } from "@/shared/ui/primitives/dropdown-menu";
import { makePromptLink, PROMPT_LINK_MAX } from "../prompt-link";
import type { PromptLinkContext } from "../types";

/** The rows of the composer menu that copy the draft as a link. */
export function CopyPromptLinkItems({
  origin,
  prompt,
  context,
  onCopy,
}: {
  /** The address of the app, such as `https://skynetml.com`. */
  origin: string;
  prompt: string;
  /** The repository and model of this chat. */
  context: PromptLinkContext;
  onCopy: (link: string) => void;
}) {
  const plain = makePromptLink(origin, prompt);
  const full = makePromptLink(origin, prompt, context);
  const icon = <LinkSimple className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />;
  if (!plain || !full)
    return (
      <DropdownMenuItem disabled>
        {icon}
        {msg(prompt.trim() ? "prompt_links.copy_too_long" : "prompt_links.copy_empty", { max: PROMPT_LINK_MAX })}
      </DropdownMenuItem>
    );
  return (
    <>
      <DropdownMenuItem onSelect={() => onCopy(plain)}>
        {icon}
        {msg("prompt_links.copy")}
      </DropdownMenuItem>
      <DropdownMenuItem onSelect={() => onCopy(full)}>
        {icon}
        {msg("prompt_links.copy_context")}
      </DropdownMenuItem>
    </>
  );
}
