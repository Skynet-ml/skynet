"use client";

import { screenText } from "@/shared/lib/screen-texts";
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
  const text = screenText("prompt_links");
  const plain = makePromptLink(origin, prompt);
  const full = makePromptLink(origin, prompt, context);
  const icon = <LinkSimple className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />;
  if (!plain || !full)
    return (
      <DropdownMenuItem disabled>
        {icon}
        {text(prompt.trim() ? "copy_too_long" : "copy_empty", { max: PROMPT_LINK_MAX })}
      </DropdownMenuItem>
    );
  return (
    <>
      <DropdownMenuItem onSelect={() => onCopy(plain)}>
        {icon}
        {text("copy")}
      </DropdownMenuItem>
      <DropdownMenuItem onSelect={() => onCopy(full)}>
        {icon}
        {text("copy_context")}
      </DropdownMenuItem>
    </>
  );
}
