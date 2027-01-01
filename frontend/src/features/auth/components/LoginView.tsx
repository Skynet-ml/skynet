"use client";

import { useEffect, useState } from "react";
import { signIn, getProviders, getSession } from "next-auth/react";
import { useRouter } from "next/navigation";
import { motion, AnimatePresence } from "motion/react";
import { GithubLogo, Fingerprint } from "@/shared/ui/icons";
import { BusyLabel, Spinner } from "@/shared/ui/spinner";
import { Bone, TextBone } from "@/shared/ui/skeleton";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { GoogleMark } from "@/shared/ui/google-mark";
import {
  browserSupportsWebAuthn,
  browserSupportsWebAuthnAutofill,
  platformAuthenticatorIsAvailable,
  startAuthentication,
  startRegistration,
  WebAuthnAbortService,
} from "@simplewebauthn/browser";
import { Button } from "@/shared/ui/primitives/button";
import { Card, CardContent } from "@/shared/ui/primitives/card";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { FieldMessage, useFieldError } from "@/shared/ui/field-error";
import { Separator } from "@/shared/ui/primitives/separator";
import { AnimatedWordmark } from "@/shared/ui/animated-wordmark";
import { LanguageSwitcher } from "@/shared/ui/language-switcher";
import { BackLink } from "@/shared/ui/back-link";
import { useStepSlide } from "@/shared/ui/use-step-slide";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { callbackPath } from "@/shared/lib/oauth-return";
import {
  appSignInParams,
  appSignInProviderOfPath,
  appSignInReturnPath,
} from "@/features/desktop-link";
import {
  getPasskeyRegistrationOptions,
  getSecurityStatus,
  registerPasskey,
  setApiAuthToken,
} from "@/shared/lib/api";
import { tI18n } from "@/shared/lib/i18n";
import { cn } from "@/shared/lib/utils";
import { track, TelemetryEvent } from "@/shared/lib/telemetry";
import { LoginHalo } from "./LoginHalo";

const ENTER_EASE = [0.16, 1, 0.3, 1] as const;

const TWOFA_LINK_CLASS =
  "inline-flex min-h-[44px] cursor-pointer items-center text-xs font-medium text-muted-foreground underline-offset-2 transition-colors hover:text-foreground hover:underline lg:min-h-0";

/**
 * Resolve where to send the user after login. next-auth's middleware appends a
 * ``callbackUrl`` query param when it bounces an unauthenticated request (e.g. a
 * ``/share/<token>`` link) to /login; honor it so the recipient lands back on
 * the page they came for. Only same-origin internal paths are accepted, so a
 * crafted ``callbackUrl`` can't turn login into an open redirect. Falls back to
 * the dashboard.
 */
function postLoginTarget(): string {
  if (typeof window === "undefined") return "/";
  const cb = new URLSearchParams(window.location.search).get("callbackUrl");
  return (cb && callbackPath(cb, window.location.origin)) || "/";
}

/**
 * OAuth round-trips leave this page entirely, so there is no moment to pause
 * on the enrollment offer the way email-code sign-ins do. Route the provider's
 * success redirect back through /login with a marker; the mount effect spots
 * it, runs the same one-time offer, and then continues to the real target
 * (still carried in ``callbackUrl``).
 */
function oauthReturnUrl(): string {
  const target = postLoginTarget();
  const params = new URLSearchParams({ passkey_offer: "1" });
  if (target !== "/") params.set("callbackUrl", target);
  return `/login?${params.toString()}`;
}

/**
 * Oversized wordmark shared by every login state, so the loading moment
 * and the credential form read as the same place. It fills the column width
 * and morphs continuously as an ambient "alive" signal.
 */
function LoginHeader() {
  return (
    <div className="w-[min(90vw,520px)]">
      <AnimatedWordmark fluid autoMorph autoMorphDuration={10000} morphSpeed={250} />
    </div>
  );
}

/**
 * Which card the form shows: the email field, the emailed-code field, or the
 * authenticator step for an account with two-step verification.
 */
type Step = "email" | "code" | "totp" | "recovery";
// The two second factors are one place: the user swaps them, and does not move on.
const STEP_PLACE: Record<Step, number> = { email: 0, code: 1, totp: 2, recovery: 2 };

const PROVIDERS_KEY = "login:providers";
// One provider button and the space below it.
const PROVIDER_ROW_PX = 54;

/** The sign-in card while its options load: as many provider buttons as it last showed. */
function SignInSkeleton({ label }: { label: string }) {
  const providers = useSkeletonRows(PROVIDERS_KEY, PROVIDER_ROW_PX, 3);
  return (
    <SkeletonStatus label={label}>
      {providers > 0 && (
        <>
          <div className="space-y-2.5">
            {Array.from({ length: providers }, (_, row) => (
              <Bone key={row} className="h-[44px] w-full" />
            ))}
          </div>
          <div className="my-5 flex items-center gap-3">
            <Separator className="flex-1" />
            <span className="text-xs font-medium uppercase tracking-wider">
              <TextBone>{msg("auth.login.divider")}</TextBone>
            </span>
            <Separator className="flex-1" />
          </div>
        </>
      )}
      <div className="space-y-2">
        <div>
          <div className="mb-1.5 text-xs font-medium">
            <TextBone>{msg("auth.login.email")}</TextBone>
          </div>
          <Bone className="h-[44px] w-full" />
        </div>
        <Bone className="h-[44px] w-full" />
      </div>
    </SkeletonStatus>
  );
}

export function LoginView() {
  const router = useRouter();
  const [mode, setMode] = useState<"loading" | "ready">("loading");
  const [oauth, setOauth] = useState<{ google: boolean; github: boolean }>({
    google: false,
    github: false,
  });
  const [step, setStep] = useState<Step>("email");
  const slide = useStepSlide(STEP_PLACE[step]);
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [twoFactorCode, setTwoFactorCode] = useState("");
  const [loading, setLoading] = useState(false);
  const fieldError = useFieldError();
  const { report: setError, clear: clearError } = fieldError;
  const error = fieldError.message;
  const [passkeyLoading, setPasskeyLoading] = useState(false);
  const [passkeySupported, setPasskeySupported] = useState(false);
  const [passkeyOffer, setPasskeyOffer] = useState<"offer" | "saving" | null>(null);
  const [localSignIn, setLocalSignIn] = useState(false);
  const [optionsFailed, setOptionsFailed] = useState(false);
  // Sending a code also sets `loading`; this tells it from the check of a code.
  const [sendingCode, setSendingCode] = useState(false);

  useEffect(() => {
    setPasskeySupported(browserSupportsWebAuthn());
  }, []);

  useEffect(() => {
    if (mode !== "ready" || step !== "email" || !passkeySupported) return;
    if (passkeyOffer) return;
    let cancelled = false;
    void (async () => {
      try {
        if (!(await browserSupportsWebAuthnAutofill())) return;
        const optionsRes = await fetch("/api/webauthn/options", { method: "POST" });
        if (!optionsRes.ok || cancelled) return;
        const options = await optionsRes.json();
        const assertion = await startAuthentication(options, true);
        if (cancelled) return;
        const result = await signIn("passkey", {
          assertion: JSON.stringify(assertion),
          redirect: false,
        });
        if (cancelled) return;
        if (!result?.error) {
          track(TelemetryEvent.LoginSucceeded, { method: "passkey_conditional" });
          finishLogin();
        }
      } catch (err) {
        const name = (err as Error)?.name;
        if (name === "AbortError" || name === "NotAllowedError") return;
        const cause = (err as { cause?: { name?: string } })?.cause?.name;
        if (cause === "AbortError" || cause === "NotAllowedError") return;
      }
    })();
    return () => {
      cancelled = true;
      WebAuthnAbortService.cancelCeremony();
    };
  }, [mode, step, passkeySupported, passkeyOffer]);

  useEffect(() => {
    // If the providers endpoint errors (network blip, mis-deployed [...nextauth]
    // route), fall back to the credential form instead of hanging on the spinner.
    const loadProviders = () =>
      getProviders()
        .then(async (providers) => {
          // The local desktop build has a single account, so the spinner
          // stays up while it signs in, and the form shows only on failure.
          if (isLocalMode() && providers?.local) {
            setLocalSignIn(true);
            const result = await signIn("local", { redirect: false }).catch(() => null);
            if (result && !result.error) {
              finishLogin();
              return;
            }
            setLocalSignIn(false);
            setError(msg("local_auth.failed"));
          }
          // The Mac app's "Continue with Google" or "Continue with GitHub" goes
          // straight to that provider. After a failed or cancelled round-trip
          // (?error=) the normal form shows.
          const query = new URLSearchParams(window.location.search);
          const appProvider = appSignInProviderOfPath(postLoginTarget());
          if (appProvider && providers?.[appProvider] && !query.get("error")) {
            void signIn(
              appProvider,
              { callbackUrl: appSignInReturnPath(postLoginTarget()) },
              appSignInParams(appProvider),
            );
            return;
          }
          setOauth({ google: !!providers?.google, github: !!providers?.github });
          setMode("ready");
        })
        .catch((err) => {
          console.warn("LoginView: getProviders failed", err);
          setOptionsFailed(true);
          setMode("ready");
        });
    // Back from the OAuth round-trip (?passkey_offer=1): keep the spinner up
    // and run the same enrollment offer email-code sign-ins get. Arriving here
    // without a session (cancelled consent, provider error) falls through to
    // the normal form.
    const returning = new URLSearchParams(window.location.search).get("passkey_offer") === "1";
    if (!returning) {
      void loadProviders();
      return;
    }
    void getSession().then((session) => {
      if (session?.backendAccessToken) return offerPasskeyOrFinish();
      return loadProviders();
    });
  }, []);

  /**
   * Localize an error code from the sign-in proxies. Backend semantic codes
   * (``accounts.*``, ``auth.not_configured``) resolve through the shared
   * backend catalog; anything else collapses to a generic "sign-in failed".
   */
  function describeError(errorCode: string): string {
    if (errorCode.startsWith("accounts.") || errorCode === "auth.not_configured") {
      return tI18n(errorCode);
    }
    return msg("auth.login.error");
  }

  /**
   * Ask the backend to email a sign-in code, then show the code step. The
   * backend answers the same for known and unknown addresses, so a new
   * address gets an account when its code is confirmed. Also the "resend"
   * action on the code step.
   */
  async function requestCode(): Promise<void> {
    const cleanEmail = email.trim().toLowerCase();
    if (!cleanEmail) return;
    const isCurrent = fieldError.begin();
    setLoading(true);
    setSendingCode(true);
    try {
      const res = await fetch("/api/email-signin/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: cleanEmail }),
      });
      if (!res.ok) {
        const data = (await res.json().catch(() => ({}))) as { error?: string };
        const refused = data.error === "accounts.invalid_email" && isCurrent();
        const show = refused ? fieldError.refuse : setError;
        show(describeError(data.error ?? ""));
        return;
      }
      setEmail(cleanEmail);
      setCode("");
      setStep("code");
    } catch {
      setError(msg("auth.login.error"));
    } finally {
      setLoading(false);
      setSendingCode(false);
    }
  }

  function handleEmailSubmit(e: React.FormEvent) {
    e.preventDefault();
    void requestCode();
  }

  /**
   * Sign in with the emailed code, plus the authenticator or recovery code
   * when the account asked for one. The provider reports the outcome in
   * ``result.code``, so the card moves to the step that can fix it.
   */
  async function submitCode(factor: { totpCode?: string; recoveryCode?: string }) {
    const isCurrent = fieldError.begin();
    setLoading(true);
    try {
      const result = await signIn("email-code", {
        email,
        code: code.trim(),
        ...factor,
        redirect: false,
      });
      if (result?.error) {
        const signal = result.code ?? "";
        setLoading(false);
        if (signal === "2fa_required") {
          setTwoFactorCode("");
          setStep("totp");
          return;
        }
        track(TelemetryEvent.LoginFailed, { method: "email_code" });
        if (signal === "2fa_invalid") {
          const show = isCurrent() ? fieldError.refuse : setError;
          show(msg("auth.login.twofa_invalid"));
          return;
        }
        // A wrong, expired or spent email code: the second factor can't help,
        // so go back to the code step.
        if (signal === "code_invalid") {
          setStep("code");
          // From the second factor step, the code field still holds the refused code.
          const show = step !== "code" || isCurrent() ? fieldError.refuse : setError;
          show(msg("auth.login.twofa_invalid"));
          return;
        }
        setError(describeError(signal));
        return;
      }
      track(TelemetryEvent.LoginSucceeded, { method: "email_code" });
      await offerPasskeyOrFinish();
    } catch {
      setError(msg("auth.login.error"));
      setLoading(false);
    }
  }

  function handleCodeSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!code.trim()) return;
    void submitCode({});
  }

  function handleTwoFactorSubmit(e: React.FormEvent) {
    e.preventDefault();
    const value = twoFactorCode.trim();
    if (!value) return;
    void submitCode(step === "totp" ? { totpCode: value } : { recoveryCode: value });
  }

  function goToStep(next: Step) {
    setStep(next);
    setTwoFactorCode("");
    clearError();
  }

  function handleOAuth(provider: "google" | "github") {
    clearError();
    void signIn(provider, { callbackUrl: oauthReturnUrl() });
  }

  /**
   * Soft-nav to the post-login target so we don't hard-reload and double-fetch
   * the dashboard, and a recipient bounced here from a /share/<token> link
   * lands back on it.
   */
  function finishLogin() {
    router.push(postLoginTarget());
    router.refresh();
  }

  /**
   * After an email-code sign-in on hardware with Face ID / Touch ID, pause once to
   * offer creating a passkey here. WebAuthn can only enroll an authenticated
   * user, so the "sign in with a passkey" button alone can never reach the
   * platform authenticator on a device with nothing stored — the browser falls
   * back to its cross-device QR sheet. Any hiccup while asking the question
   * (no platform authenticator, the status probe failing, a passkey already
   * registered) falls through to the normal redirect.
   */
  async function offerPasskeyOrFinish() {
    try {
      if (!browserSupportsWebAuthn() || !(await platformAuthenticatorIsAvailable())) {
        finishLogin();
        return;
      }
      // The session broadcast that normally feeds the api layer its bearer is
      // still in flight this soon after signIn — mint the token directly.
      const session = await getSession();
      if (!session?.backendAccessToken) {
        finishLogin();
        return;
      }
      setApiAuthToken(session.backendAccessToken);
      const status = await getSecurityStatus();
      if (status.passkeys.length > 0) {
        finishLogin();
        return;
      }
      setLoading(false);
      // The OAuth-return path arrives with the card still on its spinner.
      setMode("ready");
      setPasskeyOffer("offer");
    } catch {
      finishLogin();
    }
  }

  /**
   * Run the browser's platform-authenticator enrollment (Face ID / Touch ID
   * sheet) and store the credential.
   *
   * TEMPORARY diagnostic behaviour: enrollment was dropping users straight into
   * the app with no sheet and no message. That means create() throws a
   * cancel-class error (NotAllowedError / AbortError) before any sheet appears,
   * which is indistinguishable from a real dismissal, so the previous handler
   * swallowed it. Until the exact cause is pinned down, every failure surfaces
   * its raw name and message on the offer card and is logged, instead of
   * silently continuing. Revert to the friendly message once the cause is known.
   */
  async function enrollPasskey() {
    clearError();
    setPasskeyOffer("saving");
    try {
      const options = await getPasskeyRegistrationOptions();
      const credential = await startRegistration(
        options as unknown as Parameters<typeof startRegistration>[0],
      );
      await registerPasskey(credential, "");
      finishLogin();
    } catch (err) {
      console.error("passkey enroll failed", err);
      const name = (err as Error)?.name ?? "Error";
      const detail = (err as Error)?.message ?? String(err);
      setError(`${name}: ${detail}`);
      setPasskeyOffer("offer");
    }
  }

  async function handlePasskey() {
    clearError();
    setPasskeyLoading(true);
    WebAuthnAbortService.cancelCeremony();
    try {
      const optionsRes = await fetch("/api/webauthn/options", { method: "POST" });
      if (!optionsRes.ok) {
        setError(msg("auth.login.passkey_failed"));
        return;
      }
      const options = await optionsRes.json();
      const assertion = await startAuthentication(options);
      const result = await signIn("passkey", {
        assertion: JSON.stringify(assertion),
        redirect: false,
      });
      if (result?.error) {
        track(TelemetryEvent.LoginFailed, { method: "passkey" });
        setError(msg("auth.login.passkey_failed"));
        return;
      }
      track(TelemetryEvent.LoginSucceeded, { method: "passkey" });
      finishLogin();
    } catch (err) {
      const name = (err as Error)?.name;
      const cause = (err as { cause?: { name?: string } })?.cause?.name;
      const aborted = name === "AbortError" || cause === "AbortError";
      const notAllowed = name === "NotAllowedError" || cause === "NotAllowedError";
      if (aborted) {
        // Programmatic abort (navigating away, or a superseding ceremony) — not
        // something the user did, so it stays silent.
      } else if (notAllowed) {
        // The authenticator offered no passkey for this site, or the prompt was
        // dismissed. WebAuthn collapses both into NotAllowedError, so rather than
        // leave the button a silent dead-end, point the user at the only path
        // that makes passkey sign-in possible: sign in another way, then enroll.
        setError(msg("auth.login.passkey_none"));
      } else {
        setError(msg("auth.login.passkey_failed"));
      }
    } finally {
      setPasskeyLoading(false);
    }
  }

  const isWorking = mode === "loading";
  const showOAuth = oauth.google || oauth.github;
  const showPasskey = passkeySupported;
  useRememberedCount(
    PROVIDERS_KEY,
    isWorking || optionsFailed
      ? null
      : Number(oauth.google) + Number(oauth.github) + Number(showPasskey),
  );
  const wait = useWait({
    key: localSignIn ? "login-local-sign-in" : "login-options",
    active: isWorking,
    // A return that ends in the passkey offer did not read the options.
    failed: optionsFailed || passkeyOffer !== null,
  });
  const waitLabel = msg(localSignIn ? "local_auth.signing_in" : "auth.login.loading");

  return (
    <div className="relative flex min-h-dvh w-full items-center justify-center px-3 pb-8 pt-20 sm:px-4 sm:py-10">
      <LanguageSwitcher className="absolute end-4 top-4 z-20 bg-background/70 backdrop-blur-sm" />
      <LoginHalo />
      {/* Clear the full-height centre column so the wordmark and the (taller)
          form never collide with a halo chip. A centered radial can't
          keep both the top logo and a long form clean at once, so this is a
          vertical band: opaque across the wordmark (min(90vw, 520px), plus 16px
          on each side) and at least 30–70%, then clear 6% further out, so the
          wing chips read crisply instead of dissolving into the mask. Below
          `lg` there is no band: those cards already sit above and below the form. */}
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 z-[1] hidden [--half:max(20%,min(45vw,260px)+16px)] lg:block"
        style={{
          background:
            "linear-gradient(90deg, transparent calc(44% - var(--half)), var(--bg) calc(50% - var(--half)), var(--bg) calc(50% + var(--half)), transparent calc(56% + var(--half)))",
        }}
      />

      <motion.div
        initial={{ opacity: 0, y: 18, scale: 0.985 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ duration: 0.6, ease: ENTER_EASE }}
        className="relative z-10 w-full max-w-[420px]"
      >
        {isWorking ? (
          <div className="flex flex-col items-center">
            <LoginHeader />
            <Card className="mt-6 w-full sm:mt-9">
              <CardContent className="px-4 sm:px-6">
                <div className="relative">
                  <SignInSkeleton label={waitLabel} />
                  <WaitProgress floating wait={wait} label={waitLabel} />
                </div>
              </CardContent>
            </Card>
          </div>
        ) : (
          <div className="flex flex-col items-center">
            <LoginHeader />
            <Card className="mt-6 w-full sm:mt-9">
              <CardContent className="px-4 sm:px-6">
                {passkeyOffer ? (
                  <div className="flex flex-col items-center py-2 text-center">
                    <div className="flex size-12 items-center justify-center bg-accent">
                      <Fingerprint className="size-6 text-foreground" aria-hidden="true" />
                    </div>
                    <p className="mt-4 text-sm font-semibold text-foreground">
                      {msg("auth.login.passkey_offer_title")}
                    </p>
                    <p className="mt-1 max-w-[36ch] text-xs leading-relaxed text-muted-foreground">
                      {msg("auth.login.passkey_offer_description")}
                    </p>
                    <AnimatePresence>
                      {error && (
                        <motion.p
                          initial={{ opacity: 0, height: 0 }}
                          animate={{ opacity: 1, height: "auto" }}
                          exit={{ opacity: 0, height: 0 }}
                          transition={{ duration: 0.2 }}
                          className="mt-3 text-xs text-destructive"
                          role="alert"
                        >
                          {error}
                        </motion.p>
                      )}
                    </AnimatePresence>
                    <Button
                      type="button"
                      size="lg"
                      disabled={passkeyOffer === "saving"}
                      onClick={() => void enrollPasskey()}
                      className="mt-5 h-[44px] w-full gap-2 text-[0.9375rem] font-medium"
                    >
                      {passkeyOffer === "saving" ? (
                        <Spinner name="passkey-enroll" idle={<Fingerprint className="size-[18px]" />} />
                      ) : (
                        <Fingerprint className="size-[18px]" />
                      )}
                      {msg("auth.login.passkey_offer_accept")}
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="lg"
                      disabled={passkeyOffer === "saving"}
                      onClick={finishLogin}
                      className="mt-2 h-[44px] w-full text-[0.9375rem] font-medium text-muted-foreground"
                    >
                      {msg("auth.login.passkey_offer_skip")}
                    </Button>
                  </div>
                ) : step === "totp" || step === "recovery" ? (
                  <div key="second-factor" className={slide}>
                    <div className="mb-4">
                      <BackLink
                        onClick={() => goToStep("code")}
                        label={msg("auth.login.twofa_back")}
                      />
                    </div>
                    <p className="text-sm font-semibold text-foreground">
                      {msg("auth.login.twofa_heading")}
                    </p>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {step === "totp"
                        ? msg("auth.login.twofa_totp_hint")
                        : msg("auth.login.twofa_recovery_hint")}
                    </p>
                    <form onSubmit={handleTwoFactorSubmit} className="mt-4 space-y-2">
                      <div>
                        <Label
                          htmlFor="twofa-code"
                          className="mb-1.5 block text-xs font-medium text-muted-foreground"
                        >
                          {msg("auth.login.twofa_code_label")}
                        </Label>
                        <Input
                          id="twofa-code"
                          {...fieldError.field}
                          value={twoFactorCode}
                          onChange={(e) => {
                            setTwoFactorCode(e.target.value);
                            clearError();
                          }}
                          placeholder={step === "recovery" ? "XXXX-XXXX" : "123456"}
                          autoFocus
                          autoComplete="one-time-code"
                          inputMode={step === "recovery" ? "text" : "numeric"}
                          dir="ltr"
                          className="h-[44px] text-left"
                        />
                        <FieldMessage id={fieldError.messageId} message={error} className="mt-1" />
                      </div>
                      <Button
                        type="submit"
                        size="lg"
                        disabled={loading || !twoFactorCode.trim()}
                        className="h-[44px] w-full gap-2 text-[0.9375rem] font-medium"
                      >
                        <BusyLabel busy={loading} name="login-second-factor">
                          {msg("auth.login.twofa_verify")}
                        </BusyLabel>
                      </Button>
                    </form>
                    <div className="mt-4">
                      <button
                        type="button"
                        onClick={() => goToStep(step === "totp" ? "recovery" : "totp")}
                        className={TWOFA_LINK_CLASS}
                      >
                        {msg(
                          step === "totp"
                            ? "auth.login.twofa_use_recovery"
                            : "auth.login.twofa_use_totp",
                        )}
                      </button>
                    </div>
                  </div>
                ) : step === "code" ? (
                  <div key="code" className={slide}>
                    <div className="mb-4">
                      <BackLink
                        onClick={() => goToStep("email")}
                        label={msg("auth.login.twofa_back")}
                      />
                    </div>
                    <p className="text-sm font-semibold text-foreground">
                      {msg("auth.login.code_heading")}
                    </p>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {msg("auth.login.code_hint", { email })}
                    </p>
                    <form onSubmit={handleCodeSubmit} className="mt-4 space-y-2">
                      <div>
                        <Label
                          htmlFor="login-code"
                          className="mb-1.5 block text-xs font-medium text-muted-foreground"
                        >
                          {msg("auth.login.code_label")}
                        </Label>
                        <Input
                          id="login-code"
                          {...fieldError.field}
                          value={code}
                          onChange={(e) => {
                            setCode(e.target.value);
                            clearError();
                          }}
                          placeholder="123456"
                          autoFocus
                          autoComplete="one-time-code"
                          inputMode="numeric"
                          dir="ltr"
                          className="h-[44px] text-left"
                        />
                        <FieldMessage id={fieldError.messageId} message={error} className="mt-1" />
                      </div>
                      <Button
                        type="submit"
                        size="lg"
                        disabled={loading || !code.trim()}
                        className="h-[44px] w-full gap-2 text-[0.9375rem] font-medium"
                      >
                        <BusyLabel busy={loading && !sendingCode} name="login-code">
                          {msg("auth.login.signin_submit")}
                        </BusyLabel>
                      </Button>
                      <button
                        type="button"
                        onClick={() => void requestCode()}
                        disabled={loading}
                        className={cn(TWOFA_LINK_CLASS, "mt-2.5")}
                      >
                        <BusyLabel busy={sendingCode} name="login-email-code">
                          {msg("auth.login.twofa_resend")}
                        </BusyLabel>
                      </button>
                    </form>
                  </div>
                ) : (
                  <div key="email" className={slide}>
                    {(showOAuth || showPasskey) && (
                      <>
                        <div className="space-y-2.5">
                          {oauth.google && (
                            <Button
                              type="button"
                              variant="outline"
                              size="lg"
                              onClick={() => handleOAuth("google")}
                              className="h-[44px] w-full gap-2.5 text-[0.9375rem] font-medium"
                            >
                              <GoogleMark className="size-[18px]" />
                              {msg("auth.login.with_google")}
                            </Button>
                          )}
                          {oauth.github && (
                            <Button
                              type="button"
                              variant="outline"
                              size="lg"
                              onClick={() => handleOAuth("github")}
                              className="h-[44px] w-full gap-2.5 text-[0.9375rem] font-medium"
                            >
                              <GithubLogo className="size-[18px]" />
                              {msg("auth.login.with_github")}
                            </Button>
                          )}
                          {showPasskey && (
                            <Button
                              type="button"
                              variant="outline"
                              size="lg"
                              disabled={passkeyLoading}
                              onClick={() => void handlePasskey()}
                              className="h-[44px] w-full gap-2.5 text-[0.9375rem] font-medium"
                            >
                              {passkeyLoading ? (
                                <Spinner name="passkey-sign-in" idle={<Fingerprint className="size-[18px]" />} />
                              ) : (
                                <Fingerprint className="size-[18px]" />
                              )}
                              {msg("auth.login.passkey")}
                            </Button>
                          )}
                        </div>
                        <div className="my-5 flex items-center gap-3" aria-hidden="true">
                          <Separator className="flex-1" />
                          <span className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
                            {msg("auth.login.divider")}
                          </span>
                          <Separator className="flex-1" />
                        </div>
                      </>
                    )}

                    <form onSubmit={handleEmailSubmit} className="space-y-2">
                      <div>
                        <Label
                          htmlFor="login-email"
                          className="mb-1.5 block text-xs font-medium text-muted-foreground"
                        >
                          {msg("auth.login.email")}
                        </Label>
                        <Input
                          id="login-email"
                          {...fieldError.field}
                          type="email"
                          value={email}
                          onChange={(e) => {
                            setEmail(e.target.value);
                            clearError();
                          }}
                          placeholder={msg("auth.login.email_placeholder")}
                          autoFocus
                          autoComplete="username webauthn"
                          dir="ltr"
                          className="h-[44px] text-left"
                        />
                        <FieldMessage id={fieldError.messageId} message={error} className="mt-1" />
                      </div>
                      <Button
                        type="submit"
                        size="lg"
                        disabled={loading || !email.trim()}
                        className="h-[44px] w-full gap-2 text-[0.9375rem] font-medium"
                      >
                        <BusyLabel busy={loading} name="login-email-code">
                          {msg("auth.login.continue_email")}
                        </BusyLabel>
                      </Button>
                    </form>
                  </div>
                )}
              </CardContent>
            </Card>
          </div>
        )}
      </motion.div>
    </div>
  );
}
