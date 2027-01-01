"use client";

import { useCallback, useMemo, useState } from "react";
import { diffHunks, lineDiff } from "@/shared/lib/line-diff";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CopyButton } from "@/shared/ui/copy-button";
import { Button } from "@/shared/ui/primitives/button";
import { captureBridge } from "../bridge";
import { configKeys } from "../shortcut";
import type { SnapConfigError, SnapConfigPreview, SnapConfigRequest, SnapConfigResult, SnapKeys } from "../types";
import { ShortcutRow } from "./ShortcutRow";

const PROBLEM: Record<SnapConfigError["error"], MessageKey> = {
  unreadable: "snap_shot.config_problem_unreadable",
  keys: "snap_shot.config_problem_keys",
  binds: "snap_shot.config_problem_binds",
  include: "snap_shot.config_problem_include",
  lua: "snap_shot.config_problem_lua",
  submap: "snap_shot.config_problem_submap",
  taken: "snap_shot.config_problem_taken",
  open: "snap_shot.config_problem_open",
  "not-yours": "snap_shot.config_problem_not_yours",
  "file-kind": "snap_shot.config_problem_file_kind",
  "too-many": "snap_shot.config_problem_too_many",
  dynamic: "snap_shot.config_problem_dynamic",
  check: "snap_shot.config_problem_check",
  expired: "snap_shot.config_problem_expired",
  changed: "snap_shot.config_problem_changed",
  invalid: "snap_shot.config_problem_invalid",
  busy: "snap_shot.config_problem_busy",
  failed: "snap_shot.config_problem_failed",
};

const DEFAULT_KEYS = "Ctrl+Shift+2";

function problemText({ error, keys, file }: SnapConfigError): string {
  if (error === "taken" && file) return msg("snap_shot.config_problem_taken_in", { keys: keys ?? "", file });
  return msg(PROBLEM[error], { keys: keys ?? "" });
}

/** Write the shortcut into the config file of niri or Hyprland, as T3 Code does (MIT, CaptureShortcutConfig.tsx). The user sees each change before it is saved. */
export function ShortcutConfig({
  keys: { desktop, status, path, binding },
  takenBy,
  onRecording,
}: {
  keys: SnapKeys;
  takenBy: (shortcut: string) => string | null;
  onRecording: (on: boolean) => void;
}) {
  const [recorded, setRecorded] = useState<string | null>(null);
  const [preview, setPreview] = useState<SnapConfigPreview | null>(null);
  const [result, setResult] = useState<SnapConfigResult | null>(null);
  const [problem, setProblem] = useState<{ title: MessageKey; error: SnapConfigError } | null>(null);
  /** The user chose the file. The desktop forgets it after each request, so each later one asks again, until Cancel or an error. */
  const [customFile, setCustomFile] = useState(false);
  const [working, setWorking] = useState<"reading" | "writing" | null>(null);
  const busy = working !== null;
  const niri = desktop === "niri";
  const name = niri ? "niri" : "Hyprland";
  const changed = preview !== null && preview.before !== preview.after;
  // The keys reach Skynet only after the desktop connected to it.
  const lost = !["ready", "managed", "off"].includes(status);
  const record = useCallback((shortcut: string) => {
    setRecorded(configKeys(shortcut));
    setPreview(null);
    setProblem(null);
  }, []);

  const read = async (operation: SnapConfigRequest["operation"], choose = customFile) => {
    setWorking("reading");
    setProblem(null);
    setPreview(null);
    setResult(null);
    const answer = await captureBridge()!
      .previewShortcut!({ operation, ...(recorded && { shortcut: recorded }), ...(choose && { choose }) })
      .catch((): SnapConfigError => ({ error: "failed" }));
    if (answer && "error" in answer) setProblem({ title: "snap_shot.config_read_failed", error: answer });
    else setPreview(answer);
    if (answer) setCustomFile(choose && !("error" in answer));
    setWorking(null);
  };

  const save = async (id: string) => {
    setWorking("writing");
    setProblem(null);
    const answer = await captureBridge()!.applyShortcut!(id).catch((): SnapConfigError => ({ error: "failed" }));
    if ("error" in answer) {
      setProblem({ title: "snap_shot.config_save_failed", error: answer });
      setCustomFile(false);
      setPreview(null);
    } else setResult(answer);
    setWorking(null);
  };

  const removes = preview?.operation === "remove";
  return (
    <div className="flex flex-col gap-3 border-b border-border/40 py-3 text-xs text-muted-foreground last:border-b-0">
      {!result && (
        <ShortcutRow
          linux
          shortcut={recorded ?? preview?.shortcut ?? DEFAULT_KEYS}
          takenBy={takenBy}
          onChange={record}
          onRecording={onRecording}
          disabled={busy}
        />
      )}
      {result ? (
        <p role="status">
          {result.reloadFailed
            ? msg("snap_shot.config_reload_failed")
            : removes
              ? msg("snap_shot.config_removed")
              : msg("snap_shot.config_saved", { keys: preview?.shortcut ?? "" })}
        </p>
      ) : preview ? (
        <>
          <p>
            {changed
              ? msg(removes ? "snap_shot.config_review_remove" : "snap_shot.config_review_install")
              : msg(removes ? "snap_shot.config_none_to_remove" : "snap_shot.config_already")}
          </p>
          {changed && (
            <>
              <ConfigDiff before={preview.before} after={preview.after} />
              <p>{msg("snap_shot.config_backup_note")}</p>
            </>
          )}
          <div className="flex flex-wrap gap-2">
            {(changed || !removes) && (
              <Button
                type="button"
                size="sm"
                disabled={busy || (!removes && lost)}
                aria-busy={working === "writing"}
                onClick={() => void save(preview.id)}
              >
                {working === "writing"
                  ? msg("snap_shot.config_saving")
                  : !changed
                    ? msg("snap_shot.config_done")
                    : msg(removes ? "snap_shot.config_remove" : "snap_shot.config_save")}
              </Button>
            )}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={busy}
              onClick={() => {
                setPreview(null);
                setCustomFile(false);
              }}
            >
              {msg("snap_shot.config_cancel")}
            </Button>
          </div>
        </>
      ) : (
        <>
          <p>{msg("snap_shot.config_intro", { desktop: name })}</p>
          <div>
            <Button type="button" size="sm" disabled={busy} aria-busy={busy} onClick={() => void read("install")}>
              {msg(busy ? "snap_shot.config_reading" : "snap_shot.config_review")}
            </Button>
          </div>
        </>
      )}
      {problem && (
        <p role="alert" className="text-destructive">
          {msg(problem.title)} {problemText(problem.error)}
        </p>
      )}
      {lost && (
        <p role="status">
          {msg(status === "connecting" || status === "reconnecting" ? "snap_shot.keys_connecting" : "snap_shot.config_restart")}
        </p>
      )}
      <details>
        <summary className="cursor-pointer">{msg("snap_shot.config_advanced")}</summary>
        <div className="mt-3 flex flex-col items-start gap-3">
          <div>
            <p className="font-medium text-foreground">{msg("snap_shot.config_file")}</p>
            <bdi dir="ltr" className="block break-all font-mono">
              {preview?.path ?? path}
            </bdi>
            {niri && <p>{msg("snap_shot.config_includes")}</p>}
            {preview && preview.resolvedPath !== preview.path && (
              <p className="break-all">{msg("snap_shot.config_linked", { path: preview.resolvedPath })}</p>
            )}
            {result?.backupPath && (
              <p className="break-all">{msg("snap_shot.config_backup", { path: result.backupPath })}</p>
            )}
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => void read("install", true)}>
              {msg("snap_shot.config_choose")}
            </Button>
            <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => void read("remove")}>
              {msg("snap_shot.config_remove")}
            </Button>
            {result && (
              <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => void read("install")}>
                {msg("snap_shot.config_review")}
              </Button>
            )}
          </div>
          <p>{msg(niri ? "snap_shot.config_file_note_niri" : "snap_shot.config_file_note_hyprland")}</p>
          {binding && (
            <div className="w-full">
              <p className="font-medium text-foreground">{msg("snap_shot.config_manual")}</p>
              <p>{msg(niri ? "snap_shot.config_manual_niri" : "snap_shot.config_manual_hyprland")}</p>
              <div className="mt-1 flex items-start gap-2">
                <pre
                  dir="ltr"
                  className="max-h-40 min-w-0 flex-1 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted/40 p-2 text-left font-mono"
                >
                  {binding}
                </pre>
                <CopyButton text={binding} ariaLabel={msg("snap_shot.config_copy")} />
              </div>
            </div>
          )}
          <p>{msg("snap_shot.config_free_keys", { desktop: name })}</p>
        </div>
      </details>
    </div>
  );
}

function ConfigDiff({ before, after }: { before: string; after: string }) {
  const lines = useMemo(() => diffHunks(lineDiff(before, after)), [before, after]);
  return (
    <pre
      dir="ltr"
      aria-label={msg("snap_shot.config_diff")}
      className="max-h-80 w-full overflow-auto rounded-md border border-border/50 bg-muted/25 py-1 text-left font-mono text-[0.6875rem]/[1.6] text-foreground/85"
    >
      {lines.map((line, n) =>
        line.type === "gap" ? (
          <div key={n} className="select-none px-2.5 text-muted-foreground/70">
            {msg("optimization.blackbox.repo.browser.folded_lines", { count: line.count })}
          </div>
        ) : (
          <div
            key={n}
            data-change={line.type}
            className={cn(
              "flex gap-2 whitespace-pre-wrap break-words px-2.5",
              line.type === "add" && "bg-[#5A7247]/12 text-[#5A7247] dark:bg-[#adc899]/12 dark:text-[#adc899]",
              line.type === "del" && "bg-destructive/10 text-destructive",
            )}
          >
            <span className="w-2 shrink-0 select-none opacity-60" aria-hidden>
              {line.type === "add" ? "+" : line.type === "del" ? "−" : ""}
            </span>
            <span className="min-w-0">{line.text || " "}</span>
          </div>
        ),
      )}
    </pre>
  );
}
