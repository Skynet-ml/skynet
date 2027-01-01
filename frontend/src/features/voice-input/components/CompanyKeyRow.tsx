"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { SpeechCompany } from "@/features/local-engine/types";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ArrowSquareOut, Key } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

import { COMPANY_NAMES } from "../lib";
import { useSpeechChange } from "../use-speech-change";

/** The user's own key of one company. The engine keeps it, and it never comes back to this page. */
export function CompanyKeyRow({
  company,
  saved,
  reload,
}: {
  company: SpeechCompany;
  /** Null while the engine answers. */
  saved: boolean | null;
  reload: () => Promise<void>;
}) {
  const { busy, change } = useSpeechChange(reload);
  const [text, setText] = React.useState("");
  // OpenRouter shows a code, and the user brings it back here.
  const [signIn, setSignIn] = React.useState<{ state: string } | null>(null);
  const name = COMPANY_NAMES[company];

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    const value = text.trim();
    if (!value || busy) return;
    const done = await change(() =>
      signIn
        ? engineCall("speech", "finishSignIn", { state: signIn.state, code: value })
        : engineCall("speech", "saveKey", company, value),
    );
    // A code works one time only.
    if (done || signIn) {
      setText("");
      setSignIn(null);
    }
  };
  const openSignIn = () =>
    change(async () => {
      const { url, state } = await engineCall<{ url: string; state: string }>(
        "speech",
        "startSignIn",
      );
      window.open(url, "_blank", "noopener,noreferrer");
      setText("");
      setSignIn({ state });
    });

  const label = formatMsg("speech.key", { company: name });
  return (
    <SettingsRow
      icon={Key}
      label={label}
      description={
        saved
          ? msg("speech.key.saved")
          : signIn
            ? msg("speech.sign_in.code_hint")
            : msg("speech.key.description")
      }
    >
      {saved === null ? (
        <Bone className="h-8 w-full sm:w-44" />
      ) : saved ? (
        <Button
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => void change(() => engineCall("speech", "removeKey", company))}
        >
          {msg("speech.key.remove")}
        </Button>
      ) : (
        <form
          className="flex w-full flex-wrap items-center gap-2 sm:w-auto sm:justify-end"
          onSubmit={(event) => void save(event)}
        >
          <Input
            key={signIn ? "code" : "key"}
            type="password"
            autoComplete="off"
            dir="ltr"
            className={cn(TOUCH_FIELD_SM, "min-w-0 flex-1 sm:w-44 sm:flex-none")}
            aria-label={signIn ? msg("speech.sign_in.code") : label}
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
          <Button type="submit" size="sm" disabled={busy || !text.trim()}>
            {msg("speech.key.save")}
          </Button>
          {signIn ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => {
                setText("");
                setSignIn(null);
              }}
            >
              {msg("speech.cancel")}
            </Button>
          ) : (
            company === "openrouter" && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => void openSignIn()}
              >
                <ArrowSquareOut aria-hidden />
                {msg("speech.sign_in")}
              </Button>
            )
          )}
        </form>
      )}
    </SettingsRow>
  );
}
