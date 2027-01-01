"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall } from "@/features/local-engine";
import type { SpeechCompany, SpeechSignInStatus } from "@/features/local-engine/types";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ArrowSquareOut, Key } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

import { COMPANY_NAMES, modelFailure } from "../lib";
import { useSpeechChange } from "../use-speech-change";

const STATUS_MS = 2000;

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
  // The browser brings the sign-in back to the engine, or with `byCode` the user brings a code here.
  const [signIn, setSignIn] = React.useState<{ state: string; byCode: boolean } | null>(null);
  const name = COMPANY_NAMES[company];

  const signInEnded = React.useEffectEvent((status: SpeechSignInStatus) => {
    setSignIn(null);
    if (status !== "signed-in") toast.error(msg("speech.sign_in.not_finished"));
    void reload();
  });
  const signInLost = React.useEffectEvent((error: unknown) => {
    setSignIn(null);
    toast.error(modelFailure(error));
    void reload();
  });
  const waitsFor = signIn && !signIn.byCode ? signIn.state : null;
  React.useEffect(() => {
    if (waitsFor === null) return;
    let gone = false;
    let timer: ReturnType<typeof setTimeout>;
    const ask = () =>
      engineCall<SpeechSignInStatus>("speech", "signInStatus", waitsFor).then(
        (status) => {
          if (gone) return;
          if (status === "pending") timer = setTimeout(ask, STATUS_MS);
          else signInEnded(status);
        },
        (error: unknown) => {
          if (gone) return;
          // The sign-in goes on in the engine when one answer does not come. It ends with the engine.
          if (error instanceof EngineError && error.code === "disconnected" && error.reason !== "off" && error.reason !== "failed")
            timer = setTimeout(ask, STATUS_MS);
          else signInLost(error);
        },
      );
    void ask();
    return () => {
      gone = true;
      clearTimeout(timer);
    };
  }, [waitsFor]);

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
  const openSignIn = (byCode: boolean) =>
    change(async () => {
      const { url, state } = await engineCall<{ url: string; state: string }>(
        "speech",
        "startSignIn",
        byCode,
      );
      window.open(url, "_blank", "noopener,noreferrer");
      setText("");
      setSignIn({ state, byCode });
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
            ? msg(signIn.byCode ? "speech.sign_in.code_hint" : "speech.sign_in.waiting")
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
          {waitsFor === null && (
            <>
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
            </>
          )}
          {waitsFor !== null && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void openSignIn(true)}
            >
              {msg("speech.sign_in.use_code")}
            </Button>
          )}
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
                onClick={() => void openSignIn(false)}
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
