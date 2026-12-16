"use client";

import * as React from "react";
import { toast } from "react-toastify";
import {
  getLocalGitAccess,
  saveLocalGitMethod,
  type LocalGitAccess as Access,
} from "@/shared/lib/api";
import { GIT_METHODS, type GitMethod } from "@/shared/lib/local-git-picker";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { GitBranch } from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";

const METHOD_LABELS = {
  gh: "connectors.gitAccess.method.gh",
  credential_helper: "connectors.gitAccess.method.credential_helper",
  ssh: "connectors.gitAccess.method.ssh",
} as const satisfies Record<GitMethod, string>;

/**
 * Settings → Connectors in the Mac app: how the repository and branch pickers
 * sign in to GitHub, the GitHub connector or the Mac's own git login
 * (SKY-1257). The web app shows nothing.
 */
export function LocalGitAccess() {
  return isLocalMode() ? <GitMethodChoice /> : null;
}

/** The git method list; it reads and saves `/local/git-access`. */
function GitMethodChoice() {
  const [access, setAccess] = React.useState<Access | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  const [saving, setSaving] = React.useState(false);

  React.useEffect(() => {
    let cancelled = false;
    setFailed(false);
    getLocalGitAccess()
      .then((res) => {
        if (!cancelled) setAccess(res);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [attempt]);

  const pick = async (method: GitMethod | null) => {
    if (!access || saving || method === access.selected) return;
    setSaving(true);
    try {
      const { selected } = await saveLocalGitMethod(method);
      setAccess({ ...access, selected });
    } catch (err) {
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), {
        position: "top-center",
      });
    } finally {
      setSaving(false);
    }
  };

  const options: Array<{ method: GitMethod | null; label: string; available: boolean }> = [
    { method: null, label: msg("connectors.gitAccess.method.connector"), available: true },
    ...GIT_METHODS.map((method) => ({
      method,
      label: msg(METHOD_LABELS[method]),
      available: access?.methods[method] === true,
    })),
  ];

  return (
    <section className="flex flex-col gap-2.5">
      <h4
        id="local-git-access-title"
        className="flex items-center gap-1.5 text-[0.6875rem] font-semibold uppercase tracking-widest text-muted-foreground"
      >
        <GitBranch className="size-3.5 shrink-0" aria-hidden />
        {msg("connectors.gitAccess.title")}
      </h4>
      <p className="text-xs text-muted-foreground">{msg("connectors.gitAccess.subtitle")}</p>
      {failed ? (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
          <p className="text-sm text-muted-foreground">{msg("connectors.gitAccess.error")}</p>
          <RetryIconButton
            label={msg("connectors.retry")}
            onClick={() => setAttempt((n) => n + 1)}
          />
        </div>
      ) : !access ? (
        <LoadingState />
      ) : (
        <div
          role="radiogroup"
          aria-labelledby="local-git-access-title"
          className="flex flex-col gap-1.5"
        >
          {options.map(({ method, label, available }) => {
            const checked = access.selected === method;
            return (
              <button
                key={method ?? "connector"}
                type="button"
                role="radio"
                aria-checked={checked}
                disabled={saving || (!available && !checked)}
                onClick={() => void pick(method)}
                className={cn(
                  "flex items-center justify-between gap-3 rounded-lg border px-3 py-2.5 text-start text-sm transition-colors disabled:cursor-not-allowed disabled:opacity-60",
                  checked ? "border-primary bg-primary/5" : "border-border/50 hover:bg-muted/50",
                )}
              >
                <span>{label}</span>
                {!available && (
                  <span className="text-xs text-muted-foreground">
                    {msg("connectors.gitAccess.unavailable")}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}
    </section>
  );
}
