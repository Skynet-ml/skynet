import * as React from "react";

import { runCliId, runCliLabel } from "@/shared/lib/cli-providers";
import { modelLogoSlug } from "@/shared/lib/model-provider";
import { cn } from "@/shared/lib/utils";

// The icon set is large, and chat messages must not load it up front.
// A logo that does not load leaves the name.
const ProviderLogo = React.lazy<React.ComponentType<{ slug: string; size: number }>>(() =>
  import("@/shared/ui/provider-logo").then(
    (m) => ({ default: m.ProviderLogo }),
    () => ({ default: () => null }),
  ),
);

function Logo({ slug, size }: { slug: string; size: number }) {
  return (
    <span aria-hidden className="me-1.5 inline-flex shrink-0" style={{ width: size, height: size }}>
      <React.Suspense fallback={null}>
        <ProviderLogo slug={slug} size={size} />
      </React.Suspense>
    </span>
  );
}

/** A CLI and its model on one line: CLI icon, CLI name, middle dot, model icon, model name. */
export function CliModelName({
  cli,
  model,
  name,
  size = 14,
  iconWhenTight = false,
  className,
}: {
  cli: string;
  /** The model id that gives the icon; absent where only a name is known. */
  model?: string | null;
  /** The model's name; without one, only the CLI shows. */
  name?: string | null;
  size?: number;
  /** Where the line is too long for its place, the CLI shows only its icon. */
  iconWhenTight?: boolean;
  className?: string;
}) {
  const id = runCliId(cli);
  const lab = model ? modelLogoSlug(model) : null;
  const line = React.useRef<HTMLSpanElement>(null);
  const text = `${id} ${name ?? ""}`;
  // Kept per text, so another model starts again from the full line.
  const [tightText, setTightText] = React.useState<string | null>(null);
  const tight = iconWhenTight && !!name && tightText === text;
  React.useLayoutEffect(() => {
    if (!iconWhenTight || !name || tight) return;
    const parts = [...(line.current?.querySelectorAll("bdi") ?? [])];
    const measure = () => {
      if (parts.some((part) => part.scrollWidth > part.clientWidth)) setTightText(text);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    parts.forEach((part) => observer.observe(part));
    return () => observer.disconnect();
  }, [iconWhenTight, name, text, tight]);
  return (
    <span ref={line} dir="ltr" className={cn("inline-flex max-w-full min-w-0 items-center", className)}>
      <Logo slug={id} size={size} />
      {!tight && <bdi className="min-w-0 truncate">{runCliLabel(cli)}</bdi>}
      {name && (
        <>
          {!tight && <span className="shrink-0 whitespace-pre text-muted-foreground">{" · "}</span>}
          {/* A model of no known lab has only the CLI's icon, which already shows. */}
          {lab && lab !== id && <Logo slug={lab} size={size} />}
          <bdi className="min-w-0 truncate">{name}</bdi>
        </>
      )}
    </span>
  );
}
