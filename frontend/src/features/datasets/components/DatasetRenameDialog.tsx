"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { renameDataset, type DatasetSummary } from "@/shared/lib/api";
import { datasetEdits } from "@/shared/lib/list-edits";
import { msg } from "@/shared/lib/messages";
import { failedActionMessage } from "@/shared/lib/user-error";

/**
 * Rename one library dataset. Shared by the card's rename button and the
 * library's selection bar. The dialog closes and the list shows the new name at
 * once. The field starts with the current name on each open, or with the typed
 * name after a rename that failed.
 */
export function DatasetRenameDialog({
  dataset,
  open,
  onOpenChange,
}: {
  dataset: DatasetSummary;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [value, setValue] = React.useState(dataset.name);
  const failedName = React.useRef<string | null>(null);

  React.useEffect(() => {
    if (!open) return;
    setValue(failedName.current ?? dataset.name);
    failedName.current = null;
    // Only an open sets the field: a rename that fails later must not replace what the user types.
  }, [open]);

  const handleRename = async () => {
    const name = value.trim();
    if (!name || !open) return;
    onOpenChange(false);
    try {
      await datasetEdits.change([dataset.id], { name }, async () => {
        const saved = await renameDataset(dataset.id, name);
        return { patch: { name: saved.name, updated_at: saved.updated_at } };
      });
      toast.success(msg("datasets.toast.renamed"));
    } catch (err) {
      failedName.current = name;
      toast.error(failedActionMessage(err, msg("datasets.toast.rename_failed")));
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md">
        <DialogTitleRow title={msg("datasets.rename.title")} />
        <Input
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              void handleRename();
            }
          }}
          aria-label={msg("datasets.rename.label")}
          autoFocus
        />
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            {msg("datasets.rename.cancel")}
          </Button>
          <Button onClick={handleRename} disabled={value.trim().length === 0}>
            {msg("datasets.rename.save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
