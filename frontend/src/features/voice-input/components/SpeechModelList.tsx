"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { useOwnFolderPicker } from "@/features/computer-links/wsl-folders";
import { engineCall } from "@/features/local-engine";
import type { SpeechDownload } from "@/features/local-engine/types";
import { useCanPickFolder } from "@/shared/hooks/use-can-pick-folder";
import { formatBytes } from "@/shared/lib/formatters";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { formatMsg, msg } from "@/shared/lib/messages";
import { FolderOpen } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { ProgressBar } from "@/shared/ui/progress-bar";
import { SETTINGS_DESCRIPTION_CLASS } from "@/shared/ui/settings-row";

import { useSpeechChange } from "../use-speech-change";

export interface SpeechModelItem {
  id: string;
  name: string;
  detail?: string;
  recommended?: boolean;
  /** Missing where the model in use has another control. */
  active?: boolean;
  download: SpeechDownload;
}

const working = ({ state }: SpeechDownload) => state === "downloading" || state === "verifying";

function stateText({ state, size, downloaded, linkedFrom, failed }: SpeechDownload): string {
  const total = formatBytes(size);
  if (state === "downloading")
    return formatMsg("speech.models.downloading", { done: formatBytes(downloaded ?? 0), total });
  if (state === "verifying") return msg("speech.models.verifying");
  if (linkedFrom) return msg("speech.models.linked");
  if (state === "installed") return formatMsg("speech.models.installed", { total });
  if (failed) return formatMsg("speech.models.failed", { total });
  return formatMsg("speech.models.missing", { total });
}

/** The models that the engine can download. A download starts only on a click. */
export function SpeechModelList({
  group,
  source,
  models,
  canLink = true,
  reload,
}: {
  group: "speech" | "readAloud";
  /** The site that the files come from. */
  source: string;
  models: readonly SpeechModelItem[];
  canLink?: boolean;
  reload: () => Promise<void>;
}) {
  const { busy, change } = useSpeechChange(reload);
  const [all, setAll] = React.useState(false);
  const canPick = useCanPickFolder();
  const pickOwnFolder = useOwnFolderPicker();
  // One permission covers the download, its end, the removal and the choice of a model.
  const mayChange = usePairedMay(
    group === "speech" ? "POST /local/engine/v1/speech/downloadModel" : "POST /local/engine/v1/readAloud/downloadModel",
  );
  const mayLink = usePairedMay(
    group === "speech" ? "POST /local/engine/v1/speech/linkModels" : "POST /local/engine/v1/readAloud/linkModels",
  );
  const downloading = models.some(({ download }) => working(download));
  const short = models.filter(
    ({ recommended, active, download }) => recommended || active || download.state !== "downloadable",
  );
  const shown = all || short.length === 0 ? models : short;
  const act = (method: string, id: string) => void change(() => engineCall(group, method, id));

  const link = async () => {
    try {
      const path = await pickOwnFolder();
      if (path) await change(() => engineCall(group, "linkModels", path));
    } catch {
      toast.error(msg("speech.change_failed"));
    }
  };

  return (
    <div className="border-b border-border/40 pb-3 ps-7">
      <p className={SETTINGS_DESCRIPTION_CLASS}>{formatMsg("speech.models.source", { source })}</p>
      <ul>
        {shown.map(({ id, name, detail, active, download }) => {
          const label = (key: "download" | "cancel" | "remove" | "unlink" | "use") =>
            msg(`speech.models.${key}`);
          return (
            <li key={id} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-2 text-sm">
              <div className="min-w-0 flex-1 basis-48">
                <p className="break-words font-medium" dir="auto">
                  {name}
                </p>
                <p className={SETTINGS_DESCRIPTION_CLASS}>
                  {[detail, stateText(download)].filter(Boolean).join(" · ")}
                </p>
                {download.state === "downloading" && (
                  <ProgressBar
                    className="mt-1.5"
                    size="sm"
                    value={download.downloaded ?? 0}
                    max={download.size}
                    aria-label={name}
                  />
                )}
              </div>
              {active && <span className="text-muted-foreground">{msg("speech.models.active")}</span>}
              {active === false && download.state === "installed" && (
                <Button
                  size="sm"
                  variant="outline"
                  aria-label={`${label("use")}: ${name}`}
                  disabled={busy || !mayChange}
                  onClick={() => act("useModel", id)}
                >
                  {label("use")}
                </Button>
              )}
              {working(download) ? (
                <Button
                  size="sm"
                  variant="outline"
                  aria-label={`${label("cancel")}: ${name}`}
                  disabled={busy || !mayChange}
                  onClick={() => act("cancelDownload", id)}
                >
                  {label("cancel")}
                </Button>
              ) : download.state === "installed" ? (
                <Button
                  size="sm"
                  variant="outline"
                  aria-label={`${label(download.linkedFrom ? "unlink" : "remove")}: ${name}`}
                  disabled={busy || downloading || !mayChange}
                  onClick={() => act("removeModel", id)}
                >
                  {label(download.linkedFrom ? "unlink" : "remove")}
                </Button>
              ) : (
                <Button
                  size="sm"
                  variant="outline"
                  aria-label={`${label("download")}: ${name}`}
                  disabled={busy || downloading || !mayChange}
                  onClick={() => act("downloadModel", id)}
                >
                  {label("download")}
                </Button>
              )}
            </li>
          );
        })}
      </ul>
      <div className="flex flex-wrap gap-2 pt-1">
        {shown.length < models.length || all ? (
          <Button size="sm" variant="ghost" aria-expanded={all} onClick={() => setAll(!all)}>
            {all ? msg("speech.models.show_less") : msg("speech.models.show_all")}
          </Button>
        ) : null}
        {canLink && canPick && mayLink && (
          <Button
            size="sm"
            variant="ghost"
            disabled={busy || downloading}
            onClick={() => void link()}
          >
            <FolderOpen aria-hidden />
            {msg("speech.models.link")}
          </Button>
        )}
      </div>
    </div>
  );
}
