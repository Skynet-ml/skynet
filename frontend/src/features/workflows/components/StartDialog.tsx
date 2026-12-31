"use client";

import * as React from "react";

import { EngineError } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { BusyLabel } from "@/shared/ui/spinner";

const isObject = (text: string) => {
  try {
    const value: unknown = JSON.parse(text);
    return typeof value === "object" && value !== null && !Array.isArray(value);
  } catch {
    return false;
  }
};

/** Start one workflow now, with the input that it takes. */
export function StartDialog({
  names,
  onStart,
  onClose,
}: {
  /** The first one is chosen. */
  names: string[];
  /** Rejects when no run started. */
  onStart: (name: string, input?: string) => Promise<void>;
  onClose: () => void;
}) {
  const [name, setName] = React.useState(names[0] ?? "");
  const [input, setInput] = React.useState("");
  const [problem, setProblem] = React.useState<"input_invalid" | "input_refused" | "start_failed" | null>(null);
  const [busy, setBusy] = React.useState(false);
  const inputId = React.useId();
  const problemId = React.useId();

  const start = async () => {
    const text = input.trim();
    if (text && !isObject(text)) {
      setProblem("input_invalid");
      return;
    }
    setBusy(true);
    setProblem(null);
    try {
      await onStart(name, text || undefined);
    } catch (error) {
      setProblem(error instanceof EngineError && error.reason === "input" ? "input_refused" : "start_failed");
      setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogTitleRow
          title={msg("workflows.start_title")}
          description={msg("workflows.start_more")}
        />
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            // A dialog inside a page form must not send that form too.
            event.stopPropagation();
            if (!busy) void start();
          }}
        >
          {names.length > 1 ? (
            <Select value={name} onValueChange={setName} disabled={busy}>
              <SelectTrigger aria-label={msg("workflows.filter_workflow")} className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {names.map((each) => (
                  <SelectItem key={each} value={each}>
                    <bdi>{each}</bdi>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : (
            <bdi className="text-sm font-medium break-words">{name}</bdi>
          )}
          <div className="flex flex-col gap-1.5">
            <label htmlFor={inputId} className="text-sm">
              {msg("workflows.input")}
            </label>
            <Textarea
              id={inputId}
              dir="ltr"
              rows={4}
              spellCheck={false}
              value={input}
              placeholder="{}"
              disabled={busy}
              aria-invalid={(problem !== null && problem !== "start_failed") || undefined}
              aria-describedby={problem ? problemId : undefined}
              className="font-mono text-xs"
              onChange={(event) => {
                setInput(event.target.value);
                setProblem(null);
              }}
            />
            {problem && (
              <p id={problemId} role="alert" className="text-xs text-[var(--danger)]">
                {msg(`workflows.${problem}`)}
              </p>
            )}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
              {msg("workflows.cancel")}
            </Button>
            <Button type="submit" disabled={busy || !name}>
              <BusyLabel name="workflow-start" busy={busy}>{msg("workflows.start")}</BusyLabel>
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
