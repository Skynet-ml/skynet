import * as React from "react";

import { modelLogoSlug } from "@/shared/lib/model-provider";
import { cn } from "@/shared/lib/utils";

import { modelTagKey, modelTokens, withStoredModels, withStoredTags } from "./model-tags";
import type { ModelTag } from "./types";

// The icon set is large, and most messages on the docs and share pages tag no model.
// A logo that does not load leaves the name, and must not break the message.
const ProviderLogo = React.lazy<React.ComponentType<{ slug: string; size: number }>>(() =>
  import("@/shared/ui/provider-logo").then(
    (m) => ({ default: m.ProviderLogo }),
    () => ({ default: () => null }),
  ),
);

/** The lab's logo at the text's size, in the place of the "@" of a tagged model. */
export function ModelTagLogo({ value }: { value: string }) {
  return (
    <span
      aria-hidden
      className="me-0.5 inline-flex size-[1em] align-[-0.125em] [&>span]:size-full! [&_svg]:size-full"
    >
      <React.Suspense fallback={null}>
        <ProviderLogo slug={modelLogoSlug(value)} size={14} />
      </React.Suspense>
    </span>
  );
}

/** A tagged model in a sent message, in the look of a sent skill: the logo, the name, the effort. */
export function ModelTagToken({
  tag,
  name,
  effort,
  tone = "bubble",
}: {
  tag: ModelTag;
  /** The name as the text has it, without the "@". */
  name: string;
  /** The effort as the text has it, with the space before it. */
  effort: string;
  /** On the bubble's own fill, or on a card. */
  tone?: "bubble" | "card";
}) {
  const bubble = tone === "bubble";
  return (
    <span
      data-model-tag=""
      data-skill-name={modelTagKey(tag)}
      className={cn(
        "cursor-text rounded-[4px] box-decoration-clone px-0.5 transition-colors",
        bubble
          ? "bg-primary-foreground/20 data-[skill-hover]:bg-primary-foreground/35"
          : "bg-primary/15 text-foreground data-[skill-hover]:bg-primary/25",
      )}
    >
      <ModelTagLogo value={tag.value} />
      {/* The "@" stays in the text, so a copy of the message keeps the tag. */}
      <span className="text-[length:0px]">@</span>
      {name}
      {effort && (
        <span className={bubble ? "text-primary-foreground/85" : "text-muted-foreground"}>
          {effort}
        </span>
      )}
    </span>
  );
}

/** Plain text on a card, with the tags that the message stores. */
export function TaggedText({ text, tags }: { text: string; tags: readonly ModelTag[] }) {
  const shown = withStoredTags(text, tags);
  const tokens = modelTokens(shown, withStoredModels(tags));
  return (
    <>
      {tokens.map(({ start, nameEnd, end, tag }, i) => (
        <React.Fragment key={start}>
          {shown.slice(tokens[i - 1]?.end ?? 0, start)}
          <ModelTagToken
            tag={tag}
            name={shown.slice(start + 1, nameEnd)}
            effort={shown.slice(nameEnd, end)}
            tone="card"
          />
        </React.Fragment>
      ))}
      {shown.slice(tokens.at(-1)?.end ?? 0)}
    </>
  );
}
