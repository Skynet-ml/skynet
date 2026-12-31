"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { Plus } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Input } from "@/shared/ui/primitives/input";
import { Textarea } from "@/shared/ui/primitives/textarea";

/** One part of the details beside an item: its title, its values, and the menu that changes them. */
export function ItemGroup({
  title,
  empty,
  change = "",
  menu,
  action,
  children,
}: {
  title: string;
  /** The words when the group has nothing. */
  empty: string | false;
  change?: string;
  menu?: React.ReactNode;
  /** A control of its own in the place of the menu. */
  action?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section>
      <div className="flex min-h-8 items-center justify-between">
        <h3 className="text-sm! font-medium!">{title}</h3>
        {action}
        {menu && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label={change}
                title={change}
                className="text-muted-foreground max-lg:size-11"
              >
                <Plus />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="max-h-72 max-w-80 min-w-44">
              {menu}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      {empty ? <p className="text-sm text-muted-foreground">{empty}</p> : children}
    </section>
  );
}

/** Changes the title and the text of an item. */
export function EditItem({
  title,
  body,
  onSave,
  onClose,
}: {
  title: string;
  body: string;
  onSave: (change: { title: string; body: string }) => Promise<boolean>;
  onClose: () => void;
}) {
  const [name, setName] = React.useState(title);
  const [draft, setDraft] = React.useState(body);
  const [saving, setSaving] = React.useState(false);
  const save = async () => {
    setSaving(true);
    // The text stays here when the host does not take it.
    if (await onSave({ title: name.trim(), body: draft })) onClose();
    else setSaving(false);
  };
  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
      onKeyDown={(event) => event.key === "Escape" && onClose()}
    >
      <Input
        dir="auto"
        autoFocus
        aria-label={msg("issues.name")}
        value={name}
        className="max-lg:min-h-11"
        onChange={(event) => setName(event.target.value)}
      />
      <Textarea
        dir="auto"
        rows={8}
        aria-label={msg("issues.description")}
        placeholder={msg("issues.description")}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
      />
      <div className="flex justify-end gap-2">
        <Button type="button" size="sm" variant="ghost" onClick={onClose}>
          {msg("issues.cancel")}
        </Button>
        <Button type="submit" size="sm" disabled={saving || !name.trim()}>
          {msg("issues.save")}
        </Button>
      </div>
    </form>
  );
}

export function LabelName({ name, color }: { name: string; color: string | null }) {
  return (
    <span className="inline-flex min-w-0 items-center gap-1.5">
      {color && (
        <span aria-hidden className="size-2 shrink-0" style={{ backgroundColor: color }} />
      )}
      <bdi className="truncate">{name}</bdi>
    </span>
  );
}
