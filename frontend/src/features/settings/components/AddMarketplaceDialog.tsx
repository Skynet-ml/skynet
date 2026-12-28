"use client";

import * as React from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { addPluginMarketplace, type PluginDirectoryEntry } from "@/shared/lib/api";
import { runCliLabel } from "@/shared/lib/cli-providers";
import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Plus } from "@/shared/ui/icons";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { Segmented } from "@/shared/ui/segmented";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { WaitProgress } from "@/shared/ui/wait-progress";

type Cli = "claude-code" | "codex";

const CLIS = [
  { value: "claude-code", label: runCliLabel("claude-code") },
  { value: "codex", label: runCliLabel("codex") },
] as const;

/** Whether the text is `owner/repo` or a plain https URL. The server has the same rules in `plugin_directory.py`. */
const isMarketplaceSource = (text: string) =>
  /^[A-Za-z0-9][A-Za-z0-9-]*\/[A-Za-z0-9_][A-Za-z0-9_.-]*$/.test(text) ||
  (/^https:\/\/[A-Za-z0-9.:-]+\/[A-Za-z0-9._~/+-]+$/.test(text) && URL.canParse(text));

export function AddMarketplaceDialog({
  open,
  onOpenChange,
  onAdded,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAdded: (directory: PluginDirectoryEntry[]) => void;
}) {
  const id = React.useId();
  const [source, setSource] = React.useState("");
  const [cli, setCli] = React.useState<Cli>("claude-code");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  // The CLI can clone the whole repository of the marketplace.
  const wait = useWait({ key: `marketplace-add:${cli}`, active: busy, failed: !!error });

  const submit = async () => {
    const value = source.trim();
    if (!value || busy) return;
    if (!isMarketplaceSource(value)) {
      setError(msg("settings.plugins.marketplace.source_invalid"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      onAdded(await addPluginMarketplace(value, cli));
      setSource("");
      onOpenChange(false);
    } catch {
      setError(msg("settings.plugins.marketplace.failed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <DialogContent className="sm:max-w-md">
        <DialogTitleRow
          title={msg("settings.plugins.marketplace.add")}
          description={msg("settings.plugins.marketplace.body")}
        />
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-source`} className="text-xs">
              {msg("settings.plugins.marketplace.source")}
            </Label>
            <Input
              id={`${id}-source`}
              dir="ltr"
              value={source}
              onChange={(event) => {
                setSource(event.target.value);
                setError(null);
              }}
              placeholder="owner/repo"
              data-tab-fill
              autoComplete="off"
              spellCheck={false}
              disabled={busy}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? `${id}-error` : undefined}
              className={TOUCH_FIELD_SM}
            />
            {error && (
              <p id={`${id}-error`} role="alert" className="text-xs text-destructive">
                {error}
              </p>
            )}
          </div>
          <div className="flex flex-col gap-1.5">
            <span aria-hidden className="text-xs font-medium">
              {msg("settings.plugins.marketplace.cli")}
            </span>
            <Segmented<Cli>
              value={cli}
              onChange={setCli}
              label={msg("settings.plugins.marketplace.cli")}
              options={CLIS.map(({ value, label }) => ({
                value,
                label,
                icon: <ProviderLogo slug={value} size={16} />,
                disabled: busy,
              }))}
            />
          </div>
          <WaitProgress
            wait={wait}
            label={msg("settings.plugins.marketplace.adding")}
            className="max-w-none"
          />
          <KeyFormActions
            submitLabel={msg("connectors.local_mcp.add_button")}
            submitIcon={<Plus className="size-4" aria-hidden="true" />}
            busy={busy}
            disabled={busy || !source.trim()}
            onSubmit={() => void submit()}
            onCancel={() => !busy && onOpenChange(false)}
          />
        </form>
      </DialogContent>
    </Dialog>
  );
}
