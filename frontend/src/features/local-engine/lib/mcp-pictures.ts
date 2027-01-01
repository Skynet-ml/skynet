"use client";
/** The pictures of the engine's MCP servers, read once for all the rows of all the chats. */
import * as React from "react";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { engineCall } from "./client";

// A server that was added after the read shows its picture on a later row.
const FRESH_MS = 60_000;

let pictures: ReadonlyMap<string, string> = new Map();
let read: { at: number; done: Promise<void> } | null = null;

/** Reads the pictures, or joins the last read. A read that fails also waits, so a stopped engine is not asked by each row. */
function loadPictures(): Promise<void> {
  if (read && Date.now() - read.at < FRESH_MS) return read.done;
  const done = engineCall<Readonly<Record<string, string>>>("mcp", "serverIcons")
    .then((found) => {
      pictures = new Map(
        Object.entries(found).map(([name, picture]) => [name.toLowerCase(), picture]),
      );
    })
    .catch(() => {});
  read = { at: Date.now(), done };
  return done;
}

/** The picture of one MCP server as a data URL. Undefined outside the Mac app, for "", and when the engine has none. */
export function useMcpPicture(server: string): string | undefined {
  const key = server.toLowerCase();
  const [picture, setPicture] = React.useState(() => pictures.get(key));
  React.useEffect(() => {
    let live = true;
    const show = () => {
      if (live) setPicture(pictures.get(key));
    };
    show();
    if (key && isLocalMode() && !pictures.has(key)) void loadPictures().then(show);
    return () => {
      live = false;
    };
  }, [key]);
  return picture;
}
