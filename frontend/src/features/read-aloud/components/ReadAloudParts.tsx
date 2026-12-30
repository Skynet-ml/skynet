"use client";

import * as React from "react";
import { useEngineReady } from "@/features/local-runtime";
import { msg } from "@/shared/lib/messages";
import type { AgentMessage } from "@/shared/ui/agent/types";
import {
  changeReadAloudSettings,
  readAloudSettings,
  reader,
  useReadAloudSettings,
  useReading,
  useSystemVoices,
} from "../store";
import { ReadAloudBar } from "./ReadAloudBar";
import { ReadAloudButton } from "./ReadAloudButton";
import { ReadAloudSettings } from "./ReadAloudSettings";

const SAMPLE = "sample";
const PLACE = "data-read-aloud";

function ReplyButton({ text }: { text: string }) {
  const id = React.useId();
  const ready = useEngineReady();
  const { enabled } = useReadAloudSettings();
  const reading = useReading();
  // A reply that leaves the screen takes the reading and its bar with it.
  React.useEffect(
    () => () => {
      if (reader.reading().id === id) reader.stop();
    },
    [id],
  );
  if (!ready || !enabled) return null;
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

const jump = (id: string) =>
  document
    .querySelector(`[${PLACE}="${CSS.escape(id)}"]`)
    // The holder has no box of its own.
    ?.firstElementChild?.scrollIntoView({ block: "center" });

/** The bar of the reading, above the composer; nothing while no reply is read. */
export function ReadAloudDock({ className }: { className?: string }) {
  const { id, state, speed } = useReading();
  if (id === null || id === SAMPLE || state === "idle") return null;
  return (
    <div className={className}>
      <ReadAloudBar
        state={state}
        speed={speed}
        onPauseChange={(paused) => (paused ? reader.pause() : reader.resume())}
        onSpeed={reader.setSpeed}
        onJump={() => jump(id)}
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
