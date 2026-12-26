"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { ArrowSquareOut, FloppyDisk } from "@/shared/ui/icons";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { CONNECTORS_CHANGED_EVENT } from "../hooks/use-connectors";
import type { CredentialField, ProviderMeta } from "./providers";

const TOAST_OPTIONS = { position: "top-center" } as const;

/** One input of the credentials form; secrets are masked, long pastes get a textarea. */
function CredentialInput({
  field,
  id,
  value,
  onChange,
  autoFocus,
  onSubmit,
  onCancel,
}: {
  field: CredentialField;
  id: string;
  value: string;
  onChange: (value: string) => void;
  autoFocus: boolean;
  onSubmit: () => void;
  onCancel: () => void;
}) {
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") onCancel();
    if (e.key === "Enter" && !field.multiline) onSubmit();
  };
  if (field.multiline) {
    return (
      <Textarea
        id={id}
        dir="ltr"
        autoFocus={autoFocus}
        autoComplete="off"
        spellCheck={false}
        rows={3}
        placeholder={field.placeholder}
        data-tab-fill={field.secret ? undefined : ""}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={onKeyDown}
        className={cn(
          "min-h-[5.5rem] resize-y font-mono text-xs",
          field.secret && value && "[-webkit-text-security:disc]",
        )}
      />
    );
  }
  return (
    <Input
      id={id}
      dir="ltr"
      type={field.secret ? "password" : "text"}
      autoFocus={autoFocus}
      autoComplete="off"
      placeholder={field.placeholder}
      data-tab-fill={field.secret ? undefined : ""}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={onKeyDown}
      className={TOUCH_FIELD_SM}
    />
  );
}

/**
 * The credentials form of one dataset connector. The values go straight to the
 * backend vault. The form starts empty every time, so a saved secret never shows again.
 */
export function DatasetCredentialForm({
  meta,
  onDone,
}: {
  meta: ProviderMeta;
  /** Called after a save and on cancel; the caller closes the form. */
  onDone: () => void;
}) {
  const [values, setValues] = React.useState<Record<string, string>>({});
  const [saving, setSaving] = React.useState(false);
  const fields = meta.fields;
  const complete = fields.every((f) => !f.required || (values[f.key] ?? "").trim());

  const save = async () => {
    if (!complete || saving) return;
    setSaving(true);
    try {
      await meta.saveCredentials(
        Object.fromEntries(
          fields.map((f) => [f.key, (values[f.key] ?? "").trim()]).filter(([, v]) => v),
        ),
      );
      toast.success(meta.toastConnected, TOAST_OPTIONS);
      // The backend made the dataset connection; every open list reads it again.
      window.dispatchEvent(new Event(CONNECTORS_CHANGED_EVENT));
      onDone();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      data-dataset-form={meta.id}
      className="mt-2.5 flex flex-col gap-2 animate-in fade-in-0 slide-in-from-top-1"
    >
      {fields.map((field, index) => {
        const id = `connector-${meta.id}-${field.key}`;
        return (
          <div key={field.key} className="flex flex-col gap-1">
            <Label htmlFor={id} className="text-xs">
              {field.label}
            </Label>
            <CredentialInput
              field={field}
              id={id}
              value={values[field.key] ?? ""}
              onChange={(value) => setValues((prev) => ({ ...prev, [field.key]: value }))}
              autoFocus={index === 0}
              onSubmit={() => void save()}
              onCancel={onDone}
            />
          </div>
        );
      })}
      <p className="text-[0.6875rem] text-muted-foreground/70">
        {meta.credentialsHelp}
        {meta.helpUrl && (
          <>
            {" "}
            <a
              href={meta.helpUrl}
              target="_blank"
              rel="noreferrer noopener"
              className="inline-flex items-center gap-0.5 rounded-sm font-medium text-primary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45"
            >
              {meta.helpUrlLabel}
              <ArrowSquareOut className="size-3" />
            </a>
          </>
        )}
      </p>
      <KeyFormActions
        submitLabel={msg("settings.keys.save")}
        submitIcon={<FloppyDisk className="size-4" aria-hidden="true" />}
        busy={saving}
        disabled={!complete || saving}
        onSubmit={() => void save()}
        onCancel={onDone}
      />
    </div>
  );
}
