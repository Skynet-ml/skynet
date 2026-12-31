"use client";

import { useState, useSyncExternalStore } from "react";
import { knownEngineChats, onEngineChats } from "@/features/local-engine/chats";
import type { ChatSummary } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { EyeSlash, Plus, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Switch } from "@/shared/ui/primitives/switch";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import type { ChatListSettings } from "../settings";

/** The longest name of a tag in the engine. */
const TAG_MAX = 64;
const NO_CHATS: readonly ChatSummary[] = [];

/** The switch that hides chats by their tags, and the list of those tags while it is on. */
export function HiddenTagsRow({
  settings,
  onChange,
}: {
  settings: ChatListSettings | null;
  onChange: (patch: Partial<ChatListSettings>) => void;
}) {
  const [adding, setAdding] = useState<string | null>(null);
  const known = useSyncExternalStore(onEngineChats, knownEngineChats, () => NO_CHATS);
  const hidden = settings?.hiddenTags ?? [];
  const inUse = [...new Set(known.flatMap(({ tags }) => tags ?? []))]
    .filter((tag) => !hidden.includes(tag))
    .sort((a, b) => a.localeCompare(b));
  const name = adding?.trim() ?? "";
  const label = msg("organise_chats_settings.hide_tagged");
  const add = (tag: string) => {
    if (!tag) return;
    setAdding(null);
    if (!hidden.includes(tag)) onChange({ hiddenTags: [...hidden, tag] });
  };
  return (
    <>
      <SettingsRow
        inline
        icon={EyeSlash}
        label={label}
        description={msg("organise_chats_settings.hide_tagged_description")}
      >
        {settings ? (
          <>
            {settings.hideTagged && adding === null && (
              <TooltipButton tooltip={msg("organise_chats_settings.hidden_tag_add")}>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  className="text-muted-foreground hover:text-foreground"
                  aria-label={msg("organise_chats_settings.hidden_tag_add")}
                  onClick={() => setAdding("")}
                >
                  <Plus aria-hidden />
                </Button>
              </TooltipButton>
            )}
            <Switch
              checked={settings.hideTagged}
              aria-label={label}
              onCheckedChange={(hideTagged) => onChange({ hideTagged })}
            />
          </>
        ) : (
          <Bone className="h-5 w-9 rounded-full" />
        )}
      </SettingsRow>
      {settings?.hideTagged && (
        <ul className="flex flex-col pb-3 ps-7" aria-label={label}>
          {hidden.length === 0 && adding === null && (
            <li className="py-1.5 text-xs text-muted-foreground">
              {msg("organise_chats_settings.hidden_tags_empty")}
            </li>
          )}
          {hidden.map((tag) => {
            const remove = msg("organise_chats_settings.remove", { name: tag });
            return (
              <li key={tag} className="flex min-h-9 items-center gap-3 text-sm">
                <span className="min-w-0 flex-1 truncate" dir="auto">
                  {tag}
                </span>
                <TooltipButton tooltip={remove}>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    className="text-muted-foreground hover:text-foreground"
                    aria-label={remove}
                    onClick={() => onChange({ hiddenTags: hidden.filter((other) => other !== tag) })}
                  >
                    <X aria-hidden />
                  </Button>
                </TooltipButton>
              </li>
            );
          })}
          {adding !== null && (
            <li>
              <form
                className="flex flex-wrap items-center gap-2 py-1.5"
                onSubmit={(event) => {
                  event.preventDefault();
                  add(name);
                }}
              >
                <Input
                  autoFocus
                  dir="auto"
                  className="min-w-0 flex-1"
                  maxLength={TAG_MAX}
                  list="hidden-tag-names"
                  value={adding}
                  aria-label={msg("organise_chats_settings.hidden_tag_name")}
                  onChange={(event) => setAdding(event.target.value)}
                />
                <datalist id="hidden-tag-names">
                  {inUse.map((tag) => (
                    <option key={tag} value={tag} />
                  ))}
                </datalist>
                <Button type="submit" size="sm" disabled={!name}>
                  {msg("organise_chats_settings.save")}
                </Button>
                <Button type="button" size="sm" variant="ghost" onClick={() => setAdding(null)}>
                  {msg("organise_chats_settings.cancel")}
                </Button>
              </form>
            </li>
          )}
        </ul>
      )}
    </>
  );
}
