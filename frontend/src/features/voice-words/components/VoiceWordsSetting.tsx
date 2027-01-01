"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { useEngineRead } from "@/features/local-engine";
import type { VoiceWord } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { WORDS_MAX } from "@/shared/ui/agent/dictation-cleanup";
import { PencilSimple, Plus, TextT, Trash, type Icon } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { readVoiceWords, saveVoiceWords } from "../use-voice-words";
import { VoiceWordDialog } from "./VoiceWordDialog";

function RowButton({
  icon: RowIcon,
  label,
  disabled,
  onClick,
}: {
  icon: Icon;
  label: string;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground hover:text-foreground"
        aria-label={label}
        disabled={disabled}
        onClick={onClick}
      >
        <RowIcon aria-hidden />
      </Button>
    </TooltipButton>
  );
}

export type VoiceProject = { value: string; label: string };
const EVERYWHERE = "";

/**
 * The words that offline dictation writes in the user's own spelling: for every chat, and more for
 * one project. Nothing while the engine is off.
 */
export function VoiceWordsSetting({ loadProjects }: { loadProjects?: () => Promise<VoiceProject[]> }) {
  const [projects, setProjects] = React.useState<VoiceProject[]>([]);
  const [picked, setPicked] = React.useState(EVERYWHERE);
  React.useEffect(() => {
    let gone = false;
    // Without the projects, the list for every chat still works.
    loadProjects?.().then((found) => !gone && setProjects(found), () => undefined);
    return () => {
      gone = true;
    };
  }, [loadProjects]);
  return (
    <WordList
      key={picked}
      folder={picked || null}
      scope={
        projects.length > 0 && (
          <Select value={picked || "all"} onValueChange={(next) => setPicked(next === "all" ? EVERYWHERE : next)}>
            <SelectTrigger size="sm" className={TOUCH_FIELD_SM} aria-label={msg("voice_words.scope")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{msg("voice_words.scope.all")}</SelectItem>
              {projects.map(({ value, label }) => (
                <SelectItem key={value} value={value}>
                  <bdi>{label}</bdi>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )
      }
    />
  );
}

function WordList({ folder, scope }: { folder: string | null; scope: React.ReactNode }) {
  const read = React.useCallback(() => readVoiceWords(folder), [folder]);
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);
  const [list, setList] = React.useState<readonly VoiceWord[] | null>(null);
  const [form, setForm] = React.useState<VoiceWord | "new" | null>(null);
  const [removing, setRemoving] = React.useState(false);
  const may = usePairedMay("POST /local/engine/v1/voiceWords/save");
  React.useEffect(() => setList(data), [data]);
  if (!shown) return null;
  if (failed && !list)
    return (
      <InlineErrorRow
        className="my-2"
        message={msg("settings.engine.load_failed")}
        action={
          <Button size="sm" variant="outline" disabled={refreshing} onClick={() => void reload()}>
            {msg("settings.retry")}
          </Button>
        }
      />
    );

  const words = list ?? [];
  const keep = async (word: VoiceWord) =>
    setList(await saveVoiceWords(form === "new" ? [...words, word] : words.map((each) => (each === form ? word : each)), folder));
  const remove = async (word: VoiceWord) => {
    setRemoving(true);
    try {
      setList(await saveVoiceWords(words.filter((each) => each !== word), folder));
    } catch {
      toast.error(msg("settings.upkeep.save_failed"));
    }
    setRemoving(false);
  };

  const label = msg("voice_words.title");
  return (
    <>
      <SettingsRow inline icon={TextT} label={label} description={msg("voice_words.description")}>
        <span className="flex items-center gap-1">
          {scope}
          {list ? (
            <RowButton
              icon={Plus}
              label={msg("voice_words.add")}
              disabled={removing || !may || words.length >= WORDS_MAX}
              onClick={() => setForm("new")}
            />
          ) : (
            <Bone className="size-7" />
          )}
        </span>
      </SettingsRow>
      {words.length > 0 && (
        <ul className="flex flex-col pb-3 ps-7" aria-label={label}>
          {words.map((word) => (
            <li key={word.term} className="flex min-h-9 items-center gap-x-3 text-sm">
              <span className="flex min-w-0 flex-1 flex-col">
                <span className="truncate" dir="auto">
                  {word.term}
                </span>
                {word.aliases.length > 0 && (
                  <span className="truncate text-xs text-muted-foreground" dir="auto">
                    {word.aliases.join(", ")}
                  </span>
                )}
              </span>
              <span className="flex shrink-0 items-center gap-1">
                <RowButton
                  icon={PencilSimple}
                  label={`${msg("voice_words.edit")}: ${word.term}`}
                  disabled={removing || !may}
                  onClick={() => setForm(word)}
                />
                <RowButton
                  icon={Trash}
                  label={`${msg("voice_words.remove")}: ${word.term}`}
                  disabled={removing || !may}
                  onClick={() => void remove(word)}
                />
              </span>
            </li>
          ))}
        </ul>
      )}
      {form && (
        <VoiceWordDialog
          word={form === "new" ? null : form}
          others={words.filter((each) => each !== form)}
          onClose={() => setForm(null)}
          onSave={keep}
        />
      )}
    </>
  );
}
