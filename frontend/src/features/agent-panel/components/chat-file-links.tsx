"use client";

/**
 * File links for one chat. While the project's files are on the page, a link
 * opens there, in the panel or a dialog. Without them, the Mac app opens the
 * file in its default app. A path that names a file attached to the chat opens
 * its preview. In an engine chat, a path without a file opens the file that it
 * means, such as a path from a package's folder. In the Mac app Cmd-click shows
 * the file in Finder.
 */

import * as React from "react";

import { isKnownEngineChat } from "@/features/local-engine/chats";
import { engineImage, locateEngineFile } from "@/features/local-engine/files";
import { parseSourceKey } from "@/shared/lib/api-route";
import { baseName, resolveFileLink } from "@/shared/lib/file-links";
import { msg } from "@/shared/lib/messages";
import { useSameData } from "@/shared/lib/same-data";
import { openInDefaultApp } from "@/shared/ui/agent/file-actions";
import {
  FileLinkContext,
  LocalImageContext,
  type FileLinks,
} from "@/shared/ui/agent/markdown-media";
import { FilePage } from "@/shared/ui/agent/file-preview-body";
import { fileTilePreview } from "@/shared/ui/agent/file-tiles";
import { splitPastes } from "@/shared/ui/agent/pasted-text";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";

import { useWizardStateOptional } from "../hooks/use-wizard-state";

// The chat holds only the text it extracted from these, not the file itself.
const EXTRACTED = /\.(?:pdf|docx?|pptx?|xlsx?)$/i;
const trimSlash = (folder: string) => folder.replace(/\/+$/, "");

/**
 * Give the chat's messages file links, and the local images of an engine chat.
 *
 * Args:
 *   chatId: The chat, or null before its first message.
 *   folder: The chat's folder on this computer, or null for a web chat.
 *   messages: The chat's messages; user messages hold the attached files.
 *   children: The transcript.
 */
export function ChatFileLinks({
  chatId,
  folder,
  messages,
  children,
}: {
  chatId: string | null;
  folder: string | null;
  messages: ReadonlyArray<{ role: string; content: string }>;
  children: React.ReactNode;
}) {
  const [shown, setShown] = React.useState<{ name: string; text: string } | null>(null);
  const openFile = typeof window === "undefined" ? undefined : window.skynetDesktop?.openFile;
  const page = useWizardStateOptional()?.fileLinks ?? null;
  // The page's files answer only for the folder that this chat works in.
  const host =
    page && (!folder || (page.folder !== null && trimSlash(page.folder) === trimSlash(folder)))
      ? page
      : null;
  // Each streamed token gives new messages; new links would reach every turn of the chat.
  const attached = useSameData(
    React.useMemo(() => {
      if (folder && openFile) return new Map<string, string>();
      const files = new Map<string, string>();
      for (const m of messages)
        if (m.role === "user")
          for (const f of splitPastes(m.content).files) files.set(baseName(f.name), f.text);
      return files;
    }, [folder, openFile, messages]),
  );
  const { source, id } = parseSourceKey(chatId ?? "");
  const engineChat = folder && source === "local" && isKnownEngineChat(id) ? id : null;
  const lastOpen = React.useRef(0);
  React.useEffect(
    () => () => {
      lastOpen.current++;
    },
    [engineChat],
  );
  const links = React.useMemo<FileLinks | null>(() => {
    const openFound = async (path: string, reveal: boolean | undefined, open: (path: string) => void) => {
      const mine = ++lastOpen.current;
      const found = engineChat && (await locateEngineFile(engineChat, path));
      // The user opened another link or another chat during the search.
      if (mine !== lastOpen.current) return;
      if (!found) open(path);
      else if (trimSlash(found.folder) === trimSlash(folder!)) open(found.path);
      else if (openFile) openInDefaultApp(found.folder, found.path, reveal);
      else open(`${trimSlash(found.folder)}/${found.path}`);
    };
    if (folder && openFile)
      return {
        local: true,
        canOpen: () => true,
        open: (path, line, reveal) => {
          void openFound(path, reveal, (at) => {
            if (host) host.open(at, line, reveal);
            else openInDefaultApp(folder, at, reveal);
          });
        },
        target: (raw) => {
          if (host) return host.target(raw);
          const { path, inside, full } = resolveFileLink(raw, { folder, has: () => false });
          return { path, inside, full: full ?? raw, source: { kind: "local", folder } };
        },
      };
    if (attached.size === 0 && !host) return null;
    // A project file goes before an attached file with the same name.
    const attachedText = (path: string) =>
      host?.has(path) ? undefined : attached.get(baseName(path));
    return {
      local: false,
      canOpen: (path) => attachedText(path) !== undefined || !!host?.canOpen(path),
      open: (path, line) => {
        const text = attachedText(path);
        if (text !== undefined) setShown({ name: baseName(path), text });
        else void openFound(path, false, (at) => host?.open(at, line));
      },
      target: (path) => {
        const text = attachedText(path);
        if (text === undefined && host) return host.target(path);
        return {
          path,
          full: path,
          inside: true,
          source: null,
          text: EXTRACTED.test(path) ? undefined : text,
        };
      },
    };
  }, [folder, openFile, attached, host, engineChat]);
  const image = React.useMemo(() => {
    if (!folder || !engineChat) return null;
    return (raw: string) => {
      const { full } = resolveFileLink(raw, { folder, has: () => false });
      return full ? engineImage(engineChat, full) : Promise.reject(new Error("no path"));
    };
  }, [engineChat, folder]);
  const preview = shown ? fileTilePreview(shown.name, shown.text) : null;
  return (
    <FileLinkContext.Provider value={links}>
      <LocalImageContext.Provider value={image}>{children}</LocalImageContext.Provider>
      <Dialog open={shown !== null} onOpenChange={(open) => !open && setShown(null)}>
        <DialogContent
          aria-describedby={undefined}
          className="h-[85vh] w-[90vw] max-w-[90vw] p-0 sm:max-w-[90vw]"
        >
          <DialogTitle className="sr-only">
            {shown?.name ?? msg("shared.agent.file_preview")}
          </DialogTitle>
          {shown && preview && <FilePage name={shown.name} preview={preview} />}
          {shown && !preview && (
            <pre className="h-full overflow-auto p-4 text-sm whitespace-pre-wrap">{shown.text}</pre>
          )}
        </DialogContent>
      </Dialog>
    </FileLinkContext.Provider>
  );
}
