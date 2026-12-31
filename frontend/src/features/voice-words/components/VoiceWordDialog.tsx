"use client";

import * as React from "react";

import type { VoiceWord } from "@/features/local-engine/types";
import { formatMsg, msg } from "@/shared/lib/messages";
import { ALIASES_MAX, WORD_LENGTH_MAX, WORDS_MAX, wordProblem } from "@/shared/ui/agent/dictation-cleanup";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { FieldMessage, useFieldError } from "@/shared/ui/field-error";
import { CheckCircle, Plus } from "@/shared/ui/icons";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

const split = (text: string) => text.split(/[,،\n]/).map((part) => part.trim()).filter(Boolean);

/** Adds a word to the list of dictation, or changes one. */
export function VoiceWordDialog({
  word,
  others,
  onClose,
  onSave,
}: {
  /** Null: a new one. */
  word: VoiceWord | null;
  others: readonly VoiceWord[];
  onClose: () => void;
  /** Rejects when the engine did not keep the word. */
  onSave: (word: VoiceWord) => Promise<void>;
}) {
  const id = React.useId();
  const [term, setTerm] = React.useState(word?.term ?? "");
  const [aliases, setAliases] = React.useState(word?.aliases.join(", ") ?? "");
  const [busy, setBusy] = React.useState(false);
  const error = useFieldError();

  const submit = async () => {
    if (busy) return;
    const next = { term: term.trim(), aliases: split(aliases) };
    const problem = wordProblem(next, others);
    if (problem) {
      const limits = { length: WORD_LENGTH_MAX, aliases: ALIASES_MAX, words: WORDS_MAX };
      return error.refuse(formatMsg(`voice_words.problem.${problem}`, limits));
    }
    error.clear();
    setBusy(true);
    try {
      await onSave(next);
      onClose();
    } catch {
      error.report(msg("settings.upkeep.save_failed"));
      setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogTitleRow
          title={msg(word ? "voice_words.edit" : "voice_words.add")}
          description={msg("voice_words.dialog_description")}
        />
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-term`} className="text-xs">
              {msg("voice_words.term")}
            </Label>
            <Input
              {...error.field}
              id={`${id}-term`}
              dir="auto"
              autoComplete="off"
              spellCheck={false}
              disabled={busy}
              value={term}
              className={TOUCH_FIELD_SM}
              onChange={(event) => {
                setTerm(event.target.value);
                error.clear();
              }}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-aliases`} className="text-xs">
              {msg("voice_words.aliases")}
            </Label>
            <Input
              id={`${id}-aliases`}
              dir="auto"
              autoComplete="off"
              spellCheck={false}
              disabled={busy}
              value={aliases}
              placeholder={msg("voice_words.aliases_example")}
              className={TOUCH_FIELD_SM}
              onChange={(event) => {
                setAliases(event.target.value);
                error.clear();
              }}
            />
          </div>
          <FieldMessage id={error.messageId} message={error.message} />
          <KeyFormActions
            submitLabel={msg(word ? "project_actions.save" : "connectors.local_mcp.add_button")}
            submitIcon={
              word ? (
                <CheckCircle className="size-4" aria-hidden="true" />
              ) : (
                <Plus className="size-4" aria-hidden="true" />
              )
            }
            busy={busy}
            busyName="voice-word-save"
            disabled={busy || !term.trim()}
            onSubmit={() => void submit()}
            onCancel={() => !busy && onClose()}
          />
        </form>
      </DialogContent>
    </Dialog>
  );
}
