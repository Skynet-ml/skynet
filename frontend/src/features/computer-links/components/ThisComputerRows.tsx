"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, useEngineRead } from "@/features/local-engine";
import { COMPUTER_KINDS, type ThisComputer } from "@/features/local-engine/types";
import { ManagedRow } from "@/features/managed-policy";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Globe, PencilSimple } from "@/shared/ui/icons";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { Input } from "@/shared/ui/primitives/input";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { KIND_ICONS } from "../kinds";

const LONGEST_NAME = 64;
const read = () => engineCall<ThisComputer | null>("computerLinks", "here");
const typedName = ({ name, ownName }: ThisComputer) => (ownName ? name : "");

/** The name and the picture that the user's other computers show for this one. Nothing until the engine tells them. */
export function ThisComputerRows() {
  const { data } = useEngineRead(read);
  const [here, setHere] = React.useState<ThisComputer | null>(null);
  const [name, setName] = React.useState("");
  const last = React.useRef(0);
  const waiting = React.useRef(0);
  const savedTurn = React.useRef(0);
  const saved = React.useRef<ThisComputer | null>(null);
  const show = (next: ThisComputer) => {
    saved.current = next;
    setHere(next);
    setName(typedName(next));
  };
  React.useEffect(() => {
    if (data) show(data);
  }, [data]);
  if (!here) return null;
  const change = async (next: { name: string } | { kind: ThisComputer["kind"] } | { previewTunnel: boolean }) => {
    const turn = ++last.current;
    waiting.current += 1;
    if (!("name" in next)) setHere({ ...here, ...next });
    try {
      const answer = await engineCall<ThisComputer>("computerLinks", "changeHere", next);
      if (turn > savedTurn.current) {
        savedTurn.current = turn;
        saved.current = answer;
      }
    } catch {
      toast.error(msg("computer_links.here.failed"), { toastId: "computer-links" });
    }
    waiting.current -= 1;
    // A newer change that still waits stays on the screen.
    if (turn === last.current || waiting.current === 0) show(saved.current ?? here);
  };
  const commit = () => {
    const next = name.trim();
    if (next === typedName(here)) setName(next);
    else void change({ name: next });
  };
  return (
    <>
      <SettingsRow
        icon={PencilSimple}
        label={msg("computer_links.here.name")}
        description={msg("computer_links.here.name.description")}
      >
        <Input
          dir="auto"
          autoComplete="off"
          aria-label={msg("computer_links.here.name")}
          className={cn(TOUCH_FIELD_SM, "w-full sm:w-64")}
          maxLength={LONGEST_NAME}
          placeholder={here.ownName ? undefined : here.name}
          value={name}
          onChange={(event) => setName(event.target.value)}
          onBlur={commit}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.nativeEvent.isComposing) event.currentTarget.blur();
          }}
        />
      </SettingsRow>
      <PrefSelect
        icon={KIND_ICONS[here.kind]}
        label={msg("computer_links.here.kind")}
        description={msg("computer_links.here.kind.description")}
        value={here.kind}
        options={COMPUTER_KINDS.map((kind) => {
          const label = msg(`computer_links.kind.${kind}`);
          return {
            value: kind,
            label: kind === here.foundKind ? msg("computer_links.here.found", { kind: label }) : label,
            icon: KIND_ICONS[kind],
          };
        })}
        onChange={(kind) => void change({ kind })}
      />
      <ManagedRow paths={["limits.previewTunnel"]}>
        <PrefSwitch
          icon={Globe}
          label={msg("computer_links.here.preview_tunnel")}
          description={msg("computer_links.here.preview_tunnel.description")}
          checked={here.previewTunnel}
          onChange={(previewTunnel) => void change({ previewTunnel })}
        />
      </ManagedRow>
    </>
  );
}
