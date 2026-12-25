"use client";

import * as React from "react";
import { getMcpServerIcon } from "@/shared/lib/api";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { Plug } from "@/shared/ui/icons";

// The browser opens few connections to one host, so a slow site's logo must not hold them all.
const MAX_LOADS = 3;
const found = new Map<string, string>();
const loading = new Map<string, Promise<string | null>>();
const waiting: Array<() => void> = [];
let loads = 0;

/** Read one logo, at most once at a time for each key; a missing logo is asked for again on the next mount. */
function loadLogo(key: string, server: { name: string } | { host: string }) {
  const started = loading.get(key);
  if (started) return started;
  const load = (async () => {
    if (loads >= MAX_LOADS) await new Promise<void>((resolve) => waiting.push(resolve));
    else loads += 1;
    try {
      const { icon } = await getMcpServerIcon(server);
      if (icon) found.set(key, icon);
      return icon;
    } catch {
      return null;
    } finally {
      loading.delete(key);
      const next = waiting.shift();
      if (next) next();
      else loads -= 1;
    }
  })();
  loading.set(key, load);
  return load;
}

/** The logo of an MCP server that the Mac app finds by itself, or a plug when it has none. */
export function ServerLogo({
  name,
  host,
  version = "",
}: {
  /** A server on this Mac. */
  name?: string;
  /** The host of an account server. */
  host?: string;
  /** Changes when the server can name a new logo, such as after a sign-in. */
  version?: string;
}) {
  const owner = `${name ?? ""}|${host ?? ""}|`;
  const key = owner + version;
  // The last version whose search ended: its logo stays until the search for the new one ends.
  const [settled, setSettled] = React.useState({ key });
  const [broken, setBroken] = React.useState<string | null>(null);
  React.useEffect(() => {
    if (!isLocalMode()) return;
    const server = name ? { name } : host ? { host } : null;
    if (!server) return;
    let live = true;
    void (found.has(key) ? Promise.resolve() : loadLogo(key, server)).then(() => {
      if (live) setSettled({ key });
    });
    return () => {
      live = false;
    };
  }, [key, name, host]);

  const icon =
    found.get(key) ?? (settled.key.startsWith(owner) ? found.get(settled.key) : undefined);
  if (!icon || icon === broken)
    return <Plug className="size-5 shrink-0 text-muted-foreground" aria-hidden="true" />;
  return (
    // A site's logo is made for a light page, so the dark theme gives it a light tile.
    <img
      src={icon}
      alt=""
      draggable={false}
      onError={() => setBroken(icon)}
      className="size-5 shrink-0 rounded-[5px] object-contain duration-200 animate-in fade-in motion-reduce:animate-none dark:bg-white dark:p-0.5"
    />
  );
}
