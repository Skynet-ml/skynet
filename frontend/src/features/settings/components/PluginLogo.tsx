"use client";

import * as React from "react";

import { useDarkMode } from "@/shared/hooks/use-dark-mode";
import { getPluginLogo } from "@/shared/lib/api";
import { cn } from "@/shared/lib/utils";
import { ProviderLogo } from "@/shared/ui/provider-logo";

/** A plugin's logo, read when it comes on screen; the logo of its CLI when no logo of its own is found. */
export function PluginLogo({
  plugin,
  directory = false,
  size = 28,
}: {
  plugin: {
    id: string;
    has_logo: boolean;
    copies?: Array<{ slug: string }>;
    offers?: Array<{ slug: string }>;
  };
  /** The logo of a plugin that is not on this Mac. */
  directory?: boolean;
  size?: number;
}) {
  const { id, has_logo: ownLogo } = plugin;
  const cli = (plugin.copies ?? plugin.offers)?.[0]?.slug;
  // A logo from a site is made for a light page, so the dark theme gives it a light tile.
  const dark = useDarkMode() && ownLogo;
  const root = React.useRef<HTMLSpanElement>(null);
  const [src, setSrc] = React.useState<string | null>();

  React.useEffect(() => {
    const el = root.current;
    if (!el) return;
    let live = true;
    const load = () =>
      void getPluginLogo(id, dark, directory).then((url) => {
        if (live) setSrc(url);
      });
    if (typeof IntersectionObserver === "undefined") {
      load();
      return () => {
        live = false;
      };
    }
    const observer = new IntersectionObserver((entries) => {
      if (!entries.some((entry) => entry.isIntersecting)) return;
      observer.disconnect();
      load();
    });
    observer.observe(el);
    return () => {
      live = false;
      observer.disconnect();
    };
  }, [id, dark, directory]);

  return (
    <span
      ref={root}
      aria-hidden
      className="inline-flex shrink-0 items-center justify-center"
      style={{ width: size, height: size }}
    >
      {src ? (
        <img
          src={src}
          alt=""
          className={cn(
            "size-full rounded-md object-contain",
            !ownLogo && "dark:scheme-light dark:bg-white dark:p-0.5",
          )}
          onError={() => setSrc(null)}
        />
      ) : src === null && cli ? (
        <ProviderLogo slug={cli} size={size} />
      ) : (
        <span className="size-full rounded-md bg-muted" />
      )}
    </span>
  );
}
