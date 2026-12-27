"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { guardOpenChange } from "@/shared/ui/confirm-dialog";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { renameDataset, type DatasetSummary } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { isRefusedValue, userErrorMessage } from "@/shared/lib/user-error";
import { FieldMessage, useFieldError } from "@/shared/ui/field-error";
import { Spinner } from "@/shared/ui/spinner";

/**
 * Rename one library dataset. Shared by the card's rename button and the
 * library's selection bar; the field resets to the current name on each open.
 */
export function DatasetRenameDialog({
  dataset,
  open,
  onOpenChange,
  onRenamed,
}: {
  dataset: DatasetSummary;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onRenamed: () => void;
}) {
  const [value, setValue] = React.useState(dataset.name);
  const [renaming, setRenaming] = React.useState(false);
  const { message, messageId, refuse, report, clear, begin, field } = useFieldError();

  React.useEffect(() => {
    if (!open) return;
    setValue(dataset.name);
    clear();
  }, [open, dataset.name, clear]);

  const handleRename = async () => {
    const name = value.trim();
    if (!name || renaming) return;
    const isCurrent = begin();
    setRenaming(true);
    try {
      await renameDataset(dataset.id, name);
      toast.success(msg("datasets.toast.renamed"));
      onOpenChange(false);
      onRenamed();
    } catch (err) {
      const text = userErrorMessage(err, msg("datasets.toast.rename_failed"));
      if (!isCurrent()) toast.error(text);
      else if (isRefusedValue(err)) refuse(text);
      else report(text);
    } finally {
      setRenaming(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={guardOpenChange(renaming, onOpenChange)}>
      <DialogContent className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md">
        <DialogTitleRow title={msg("datasets.rename.title")} />
        <div>
          <Input
            {...field}
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
              clear();
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                void handleRename();
              }
            }}
            aria-label={msg("datasets.rename.label")}
            autoFocus
          />
          <FieldMessage id={messageId} message={message} className="mt-1" />
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={renaming}>
            {msg("datasets.rename.cancel")}
          </Button>
          <Button
            onClick={handleRename}
            disabled={renaming || value.trim().length === 0}
            aria-busy={renaming || undefined}
          >
            {renaming ? (
              <>
                <Spinner />
                {/* The spinner replaces the label, so keep the button's name for screen readers. */}
                <span className="sr-only">{msg("datasets.rename.save")}</span>
              </>
            ) : (
              msg("datasets.rename.save")
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
