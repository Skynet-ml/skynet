"use client";

/**
 * File links for one chat, as in Claude: in the Mac app a path inside the
 * chat's folder opens in its default app (Cmd-click shows it in Finder); on
 * the web a path that names a file attached to the chat opens its preview.
 */

import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import { FileLinkContext, type FileLinks } from "@/shared/ui/agent/markdown-media";
import { FilePage } from "@/shared/ui/agent/file-preview-body";
import { fileTilePreview } from "@/shared/ui/agent/file-tiles";
import { splitPastes } from "@/shared/ui/agent/pasted-text";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";

const baseName = (path: string) => path.slice(path.lastIndexOf("/") + 1);

/**
 * Give the chat's messages file links.
 *
 * Args:
 *   folder: The chat's folder on this computer, or null for a web chat.
 *   messages: The chat's messages; user messages hold the attached files.
 *   children: The transcript.
 */
export function ChatFileLinks({
  folder,
  messages,
  children,
}: {
  folder: string | null;
  messages: ReadonlyArray<{ role: string; content: string }>;
  children: React.ReactNode;
}) {
  const [shown, setShown] = React.useState<{ name: string; text: string } | null>(null);
  const openFile = typeof window === "undefined" ? undefined : window.skynetDesktop?.openFile;
  const attached = React.useMemo(() => {
    if (folder && openFile) return new Map<string, string>();
    const files = new Map<string, string>();
    for (const m of messages)
      if (m.role === "user")
        for (const f of splitPastes(m.content).files) files.set(baseName(f.name), f.text);
    return files;
  }, [folder, openFile, messages]);
  const links = React.useMemo<FileLinks | null>(() => {
    if (folder && openFile)
      return {
        local: true,
        canOpen: () => true,
        open: (path, _line, reveal) =>
          void openFile(folder, path, reveal).then((ok) => {
            if (!ok) toast.error(msg("shared.agent.open_file_failed", { path }));
          }),
      };
    if (attached.size === 0) return null;
    return {
      local: false,
      canOpen: (path) => attached.has(baseName(path)),
      open: (path) => {
        const name = baseName(path);
        const text = attached.get(name);
        if (text !== undefined) setShown({ name, text });
      },
    };
  }, [folder, openFile, attached]);
  const preview = shown ? fileTilePreview(shown.name, shown.text) : null;
  return (
    <FileLinkContext.Provider value={links}>
      {children}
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
