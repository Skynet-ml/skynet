"use client";

import * as React from "react";
import { useEngineReady } from "@/features/local-runtime";
import { msg } from "@/shared/lib/messages";
import type { AgentMessage } from "@/shared/ui/agent/types";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import {
  changeReadAloudSettings,
  readAloudSettings,
  reader,
  useReadAloudSettings,
  useReading,
  useSystemVoices,
} from "../store";
import { followReading, PAINT } from "../follow-reading";
import { ReadAloudBar } from "./ReadAloudBar";
import { ReadAloudButton } from "./ReadAloudButton";
import { ReadAloudSettings } from "./ReadAloudSettings";

const SAMPLE = "sample";
const PLACE = "data-read-aloud";

function ReplyButton({ text }: { text: string }) {
  const id = React.useId();
  const ready = useEngineReady();
  const may = usePairedMay("POST /local/engine/v1/readAloud/start");
  const { enabled } = useReadAloudSettings();
  const reading = useReading();
  // A reply that leaves the screen takes the reading and its bar with it.
  React.useEffect(
    () => () => {
      if (reader.reading().id === id) reader.stop();
    },
    [id],
  );
  if (!ready || !enabled || !may) return null;
  return (
    <span {...{ [PLACE]: id }} className="contents">
      <ReadAloudButton
        state={reading.id === id ? reading.state : "idle"}
        onStart={() => void reader.start(id, text, readAloudSettings())}
        onResume={reader.resume}
        onStop={reader.stop}
      />
    </span>
  );
}

/** The read-aloud action of a reply, for the slot beside Copy. */
export const renderReadAloud = ({ content }: AgentMessage) =>
  content.trim() ? <ReplyButton text={content} /> : null;

const placeOf = (id: string) => document.querySelector(`[${PLACE}="${CSS.escape(id)}"]`);

/** Mark and follow the words of the reply that is read; the result goes to the word now. */
function useFollowing(id: string | null): () => void {
  const { skipCode } = useReadAloudSettings();
  const show = React.useRef<(() => boolean) | null>(null);
  React.useEffect(() => {
    const root = id === null || id === SAMPLE ? null : placeOf(id)?.closest("[data-agent-reply]");
    if (!root) return;
    const following = followReading(root, skipCode, reader);
    show.current = following.show;
    return () => {
      show.current = null;
      following.end();
    };
  }, [id, skipCode]);
  return () => {
    if (id === null || show.current?.()) return;
    // The holder has no box of its own.
    placeOf(id)?.firstElementChild?.scrollIntoView({ block: "center" });
  };
}

/** The bar of the reading, above the composer; nothing while no reply is read. */
export function ReadAloudDock({ className }: { className?: string }) {
  const { id, state, speed } = useReading();
  const jump = useFollowing(id);
  if (id === null || id === SAMPLE || state === "idle") return null;
  return (
    <div className={className}>
      <style>{PAINT}</style>
      <ReadAloudBar
        state={state}
        speed={speed}
        onPauseChange={(paused) => (paused ? reader.pause() : reader.resume())}
        onSpeed={reader.setSpeed}
        onJump={jump}
        onStop={reader.stop}
      />
    </div>
  );
}

/** The rows of Settings > Chat; nothing while the engine is off. */
export function ReadAloudRows() {
  const ready = useEngineReady();
  const settings = useReadAloudSettings();
  const voices = useSystemVoices();
  const sampling = useReading().id === SAMPLE;
  React.useEffect(
    () => () => {
      if (reader.reading().id === SAMPLE) reader.stop();
    },
    [],
  );
  if (!ready) return null;
  return (
    <ReadAloudSettings
      settings={settings}
      voices={voices}
      sampling={sampling}
      onChange={changeReadAloudSettings}
      onSample={(play) =>
        play ? void reader.start(SAMPLE, msg("read_aloud.sample_text"), settings) : reader.stop()
      }
    />
  );
}
