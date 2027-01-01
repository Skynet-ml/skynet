"use client";

import * as React from "react";
import MCP from "@lobehub/icons/es/MCP";
import { getMcpServerIcon } from "@/shared/lib/api";
import { queueLogo } from "@/shared/lib/logo-queue";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";

const found = new Map<string, string>();
const loading = new Map<string, Promise<void>>();

/** Read one logo, at most once at a time for each key; a missing logo is asked for again on the next mount. */
function loadLogo(key: string, server: { name: string } | { host: string }) {
  const started = loading.get(key);
  if (started) return started;
  const load = queueLogo(() => getMcpServerIcon(server))
    .then(({ icon }) => {
      if (icon) found.set(key, icon);
    })
    .catch(() => {})
    .finally(() => loading.delete(key));
  loading.set(key, load);
  return load;
}

/** The logo of an MCP server that the Mac app finds by itself, or the MCP logo when it has none. */
export function ServerLogo({
  name,
  host,
  version = "",
  picture,
  fallback,
  className,
}: {
  /** A server on this Mac. */
  name?: string;
  /** The host of an account server. */
  host?: string;
  /** Changes when the server can name a new logo, such as after a sign-in. */
  version?: string;
  /** A picture that the engine already found; nothing is searched for it. */
  picture?: string;
  /** Shows in place of the MCP logo, such as the logo of the plugin that brings the server. */
  fallback?: React.ReactNode;
  className?: string;
}) {
  const owner = `${name ?? ""}|${host ?? ""}|`;
  const key = owner + version;
  // The last version whose search ended: its logo stays until the search for the new one ends.
  const [settled, setSettled] = React.useState({ key, done: false });
  const [broken, setBroken] = React.useState<string | null>(null);
  React.useEffect(() => {
    const server = name ? { name } : host ? { host } : null;
    let live = true;
    const search =
      server && isLocalMode() && !found.has(key) ? loadLogo(key, server) : Promise.resolve();
    void search.then(() => {
      if (live) setSettled({ key, done: true });
    });
    return () => {
      live = false;
    };
  }, [key, name, host]);

  const icon =
    picture ??
    found.get(key) ?? (settled.key.startsWith(owner) ? found.get(settled.key) : undefined);
  if (!icon || icon === broken) {
    if (!settled.done || !settled.key.startsWith(owner))
      return <span className={cn("size-5 shrink-0", className)} aria-hidden="true" />;
    return (
      fallback ?? (
        <span className={cn("size-5 shrink-0 text-foreground", className)} aria-hidden="true">
          <MCP size="100%" />
        </span>
      )
    );
  }
  return (
    // A site's logo is made for a light page, so the dark theme gives it a light tile.
    <img
      src={icon}
      alt=""
      draggable={false}
      onError={() => setBroken(icon)}
      className={cn(
        "size-5 shrink-0 rounded-none object-contain duration-200 animate-in fade-in motion-reduce:animate-none dark:scheme-light dark:bg-white dark:p-0.5",
        className,
      )}
    />
  );
}
