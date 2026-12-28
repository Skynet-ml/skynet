"use client";

import { useEffect, useMemo, useState } from "react";

import { ArrowSquareOut, GithubLogo, PencilSimple } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SearchField } from "@/shared/ui/search-field";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { IconButtonBone, Skeleton, TextBone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { GitLab } from "@/shared/ui/brand-marks";
import { listGithubRepositories, REPO_HOST_NAMES, type GithubRepository, type RepoHost } from "@/shared/lib/api";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";

import { isRepoPath } from "../../lib/wizard-v2";

// Long enough that typing a whole owner/name asks the host once, not per key.
const LOOKUP_DELAY_MS = 400;
// A pasted web URL or ``git@host:path`` clone address. The server turns it into
// a path, or answers ``other_repo_host`` for a self-managed server.
const SCP_URL = /^[\w.-]+@([^:/\s]+):(.+)$/;
const CLOUD_HOSTS: Record<RepoHost, string> = { github: "github.com", gitlab: "gitlab.com" };
// Page words that older GitLab URLs put after the project without ``/-/``.
const LEGACY_PAGES = new Set(["tree", "blob", "commits", "merge_requests"]);

/**
 * True when ``text`` is a GitLab URL on another server than the
 * cloud host, as the server's ``repo_path`` compares it. Such a URL must not
 * match a listed repository of the same path; the server names the host.
 */
export function isOtherHostUrl(text: string, host: RepoHost): boolean {
  if (host === "github") return false;
  let name: string;
  const scp = SCP_URL.exec(text);
  if (scp) name = scp[1] ?? "";
  else if (text.includes("://")) {
    try {
      name = new URL(text).hostname;
    } catch {
      return false;
    }
  } else return false;
  name = name.toLowerCase().replace(/\.$/, "");
  return name !== CLOUD_HOSTS[host] && name !== `www.${CLOUD_HOSTS[host]}`;
}

/**
 * The repository path in a pasted GitLab URL, lower case, as the
 * server's ``repo_path`` reads it; null when ``text`` is not a URL.
 */
export function pastedRepoPath(text: string, host: RepoHost): string | null {
  if (host === "github") return null;
  let path: string;
  const scp = SCP_URL.exec(text);
  if (scp) path = scp[2] ?? "";
  else if (text.includes("://")) {
    try {
      path = decodeURIComponent(new URL(text).pathname);
    } catch {
      return null;
    }
  } else return null;
  let parts = (path.split("/-/")[0] ?? "").replace(/^\/+|\/+$/g, "").split("/");
  // A project has a group and a name, so only a third or later segment starts a page.
  const page = parts.findIndex((part, index) => index >= 2 && LEGACY_PAGES.has(part));
  if (page !== -1) parts = parts.slice(0, page);
  return parts.join("/").replace(/^\/+|\/+$/g, "").replace(/\.git$/, "").toLowerCase();
}

/**
 * The ``owner/name`` of a typed GitHub path, web URL or ``git@github.com:`` clone
 * address; null for anything else.
 */
export function githubRepoPath(text: string): string | null {
  let path = text;
  const scp = SCP_URL.exec(text);
  if (scp) {
    if ((scp[1] ?? "").toLowerCase() !== "github.com") return null;
    path = scp[2] ?? "";
  } else if (text.includes("://")) {
    try {
      const url = new URL(text);
      if (!["github.com", "www.github.com"].includes(url.hostname.toLowerCase())) return null;
      path = url.pathname.split("/").slice(1, 3).join("/");
    } catch {
      return null;
    }
  }
  path = path.replace(/^\/+|\/+$/g, "").replace(/\.git$/, "");
  return isRepoPath(path, "github") ? path : null;
}

/** The host's logo: GitHub's icon, or the GitLab mark at ``size`` pixels. */
export function HostMark({ host, size, className }: { host: RepoHost; size: number; className?: string }) {
  if (host === "github") return <GithubLogo className={className} aria-hidden="true" />;
  return (
    <span className={cn("inline-flex items-center justify-center", className)} aria-hidden="true">
      <GitLab.Mark size={size} />
    </span>
  );
}

/** The reason a typed repository lookup failed, read from the API error's code and params. */
export function RepoLookupError({ error }: { error: unknown }) {
  // userErrorMessage logs the raw error, so it runs once per error, not per render.
  const message = useMemo(() => userErrorMessage(error), [error]);
  return <InlineErrorRow message={message} />;
}

/** A link that opens ``fullName`` on the host's website in a new tab, with a tooltip. */
function RepoLink({
  host,
  fullName,
  className,
}: {
  host: RepoHost;
  fullName: string;
  className?: string;
}) {
  const label = msg("submit.blackbox.repo.open", { host: REPO_HOST_NAMES[host] });
  return (
    <TooltipButton tooltip={label}>
      <Button
        asChild
        variant="ghost"
        size="icon-sm"
        // Each row has one: the name tells the links apart in a list of links.
        aria-label={`${label}: ${fullName}`}
        className={cn("size-11 shrink-0 lg:size-8", className)}
      >
        <a
          href={`https://${CLOUD_HOSTS[host]}/${fullName}`}
          target="_blank"
          rel="noopener noreferrer"
        >
          <ArrowSquareOut className="size-4 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5" aria-hidden="true" />
        </a>
      </Button>
    </TooltipButton>
  );
}

/**
 * Loading rows at a listed repository's geometry: icon, name and open link, in
 * the list's own gap and height limit, so the swap to real rows shifts nothing.
 */
function RepoRowsSkeleton({ layoutKey }: { layoutKey: string }) {
  // The list scrolls past six rows, so more bones are never seen.
  const rows = Math.min(useSkeletonRows(layoutKey, 48, 3), 6);
  // The list was empty the last time, so its bone is the box that it showed.
  if (rows === 0) {
    return (
      <SkeletonStatus label={msg("submit.blackbox.repo.repos_loading")}>
        <div className="rounded-xl border border-dashed border-border px-4 py-6 text-center text-sm">
          <TextBone>{msg("submit.blackbox.repo.repos_empty")}</TextBone>
        </div>
      </SkeletonStatus>
    );
  }
  return (
    <SkeletonStatus label={msg("submit.blackbox.repo.repos_loading")}>
      <div className="flex max-h-80 flex-col gap-1.5 overflow-hidden rounded-xl">
        {Array.from({ length: rows }, (_, i) => (
          <div
            key={i}
            className="relative flex min-h-14 items-center gap-3 rounded-xl border border-border p-3 pe-14 lg:min-h-12 lg:pe-12"
          >
            <Skeleton width={16} height={16} containerClassName="flex shrink-0 leading-none" />
            <Skeleton width="45%" height={14} containerClassName="flex-1 leading-none" />
            <IconButtonBone className="absolute end-1.5 top-1/2 size-11 -translate-y-1/2 lg:size-8" />
          </div>
        ))}
      </div>
    </SkeletonStatus>
  );
}

/**
 * The linked account's repositories as a searchable list. Typing a full
 * ``owner/name`` the list lacks asks the host for it, so a public repository
 * outside the account can still be chosen.
 */
export function RepoPicker({
  value,
  onPick,
  host = "github",
}: {
  value: string;
  onPick: (repo: GithubRepository) => void;
  host?: RepoHost;
}) {
  const [repos, setRepos] = useState<GithubRepository[] | null>(null);
  const layoutKey = `submit:repos:${host}`;
  useRememberedCount(layoutKey, repos ? repos.length : null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [search, setSearch] = useState("");
  const [offer, setOffer] = useState<GithubRepository | null>(null);
  const [lookupError, setLookupError] = useState<unknown>(null);
  // The host answered the lookup, so an empty list means it has no such repository.
  const [lookedUp, setLookedUp] = useState(false);
  const wait = useWait({ key: `submit-repos:${host}`, active: repos === null && !failed, failed });
  // A chosen repository folds the list away until the user asks to change it.
  const [browsing, setBrowsing] = useState(() => !isRepoPath(value.trim(), host));
  // The runtime env is read in the browser only.
  const [mac, setMac] = useState(false);
  useEffect(() => setMac(isLocalMode()), []);

  useEffect(() => {
    let cancelled = false;
    setFailed(false);
    setRepos(null);
    listGithubRepositories("", host)
      .then((res) => {
        if (!cancelled) setRepos(res.repositories);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [attempt, host]);

  const otherHost = isOtherHostUrl(search.trim(), host);
  const pasted = pastedRepoPath(search.trim(), host);
  const target = pasted ?? search.trim().toLowerCase();
  const matches = useMemo(
    () => (otherHost ? [] : (repos ?? []).filter((repo) => repo.full_name.toLowerCase().includes(target))),
    [repos, target, otherHost],
  );
  const listed = matches.some((repo) => repo.full_name.toLowerCase() === target);
  const lookup = repos !== null && !listed && (pasted !== null || isRepoPath(search.trim(), host));

  useEffect(() => {
    setOffer(null);
    setLookupError(null);
    setLookedUp(false);
    if (!lookup) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      listGithubRepositories(search.trim(), host)
        .then((res) => {
          const found = res.repositories.find((repo) => repo.full_name.toLowerCase() === target);
          if (cancelled) return;
          setOffer(found ?? null);
          setLookedUp(true);
        })
        .catch((err: unknown) => {
          // The list still works; the row tells why the typed repository is not offered.
          if (!cancelled) setLookupError(err);
        });
    }, LOOKUP_DELAY_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [lookup, search, target, host]);

  const looking = lookup && !lookedUp && lookupError === null;
  const lookupWait = useWait({
    key: `submit-repo-lookup:${host}`,
    active: looking,
    subject: search,
    failed: !lookedUp,
  });
  const lookupText = msg("submit.blackbox.repo.repos_lookup", { provider: REPO_HOST_NAMES[host] });

  if (!browsing && value.trim()) {
    return (
      <div className="flex items-center gap-3 rounded-xl border border-border bg-background p-3">
        <HostMark host={host} size={20} className="size-5 shrink-0 text-foreground" />
        <span
          className="min-w-0 flex-1 truncate text-start font-mono text-sm font-semibold rtl:text-right"
          dir="ltr"
        >
          {value}
        </span>
        <TooltipButton tooltip={msg("submit.blackbox.repo.change")}>
          <Button
            id="bb-repo-name"
            type="button"
            variant="ghost"
            size="icon-sm"
            onClick={() => setBrowsing(true)}
            aria-label={msg("submit.blackbox.repo.change")}
            className="size-11 shrink-0 lg:size-8"
          >
            <PencilSimple className="size-4" aria-hidden="true" />
          </Button>
        </TooltipButton>
      </div>
    );
  }

  // The Mac app lists GitHub with its own git (SKY-1239). When that fails, the
  // picker says how to set it up and still takes a typed or pasted repository.
  const macAdvice = failed && mac && host === "github";
  const typed = macAdvice ? githubRepoPath(search.trim()) : null;
  const rows = macAdvice
    ? typed
      ? [
          {
            full_name: typed,
            private: null,
            description: null,
            language: null,
            default_branch: null,
            pushed_at: null,
          },
        ]
      : []
    : offer
      ? [offer, ...matches]
      : matches;
  const pick = (repo: GithubRepository) => {
    onPick(repo);
    setBrowsing(false);
    setSearch("");
  };

  return (
    <div className="flex flex-col gap-2">
      {/* The wizard's validation focuses this when the repository is missing. */}
      <div id="bb-repo-name" tabIndex={-1} className="outline-none">
        <SearchField
          value={search}
          onValueChange={setSearch}
          placeholder={msg("submit.blackbox.repo.search")}
        />
      </div>
      {failed ? (
        <InlineErrorRow
          message={msg(
            macAdvice ? "submit.blackbox.repo.mac_git_advice" : "submit.blackbox.repo.repos_failed",
          )}
          action={
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setAttempt((n) => n + 1)}
              className="min-h-11 shrink-0 lg:min-h-8"
            >
              {msg("submit.blackbox.repo.retry")}
            </Button>
          }
        />
      ) : null}
      {failed && rows.length === 0 ? null : repos === null && !failed ? (
        <div className="relative">
          <RepoRowsSkeleton layoutKey={layoutKey} />
          <WaitProgress floating wait={wait} label={msg("submit.blackbox.repo.repos_loading")} />
        </div>
      ) : lookupError !== null && rows.length === 0 ? (
        <RepoLookupError error={lookupError} />
      ) : rows.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border px-4 py-6 text-center text-sm text-muted-foreground">
          {looking ? (
            <>
              <span
                role="status"
                className={lookupWait ? "sr-only" : "inline-flex items-center gap-2"}
              >
                <Spinner size="sm" />
                {lookupText}
              </span>
              <WaitProgress className="mx-auto" wait={lookupWait} label={lookupText} />
            </>
          ) : (
            msg("submit.blackbox.repo.repos_empty")
          )}
        </div>
      ) : (
        <ul
          aria-label={msg("submit.blackbox.repo.repository_label")}
          className="flex max-h-80 flex-col gap-1.5 overflow-y-auto overscroll-contain rounded-xl"
        >
          {rows.map((repo) => {
            const selected = repo.full_name === value.trim();
            return (
              <li key={repo.full_name} className="relative">
                <button
                  type="button"
                  aria-pressed={selected}
                  onClick={() => pick(repo)}
                  className={cn(
                    "flex min-h-14 w-full cursor-pointer items-center gap-3 rounded-xl border p-3 pe-14 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C8A882]/45 lg:min-h-12 lg:pe-12",
                    selected
                      ? "border-foreground/40 bg-muted/60"
                      : "border-border bg-background hover:border-[#C8A882] hover:bg-muted/30",
                  )}
                >
                  <HostMark
                    host={host}
                    size={16}
                    className="size-4 shrink-0 text-muted-foreground"
                  />
                  <span
                    className="min-w-0 flex-1 truncate text-start font-mono text-sm font-semibold rtl:text-right"
                    dir="ltr"
                  >
                    {repo.full_name}
                  </span>
                </button>
                <RepoLink
                  host={host}
                  fullName={repo.full_name}
                  className="absolute end-1.5 top-1/2 -translate-y-1/2"
                />
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
