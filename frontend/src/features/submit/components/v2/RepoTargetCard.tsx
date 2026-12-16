"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";
import { toast } from "react-toastify";

import { cn } from "@/shared/lib/utils";
import {
  CaretDown,
  Check,
  CircleNotch,
  FolderOpen,
  FolderPlus,
  GitBranch,
  Globe,
  Lock,
  MagnifyingGlass,
  Plus,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { selectTriggerClass } from "@/shared/ui/primitives/select";
import { Segmented } from "@/shared/ui/segmented";
import { TOUCH_FIELD } from "@/shared/ui/touch";
import { CONNECTORS_CHANGED_EVENT, useConnectors } from "@/features/connectors";
import { useSettingsModal } from "@/features/settings";
import {
  connectLocalRelay,
  createGithubRepository,
  getLocalGitAccess,
  listGithubBranches,
  previewLocalEnvSecrets,
  SAVED_SECRETS_CHANGED_EVENT,
  type LocalEnvPreview,
  listRepoCommits,
  startConnectorOAuth,
  REPO_HOST_NAMES as HOST_NAMES,
  REPO_HOSTS,
  type RepoCommit,
  type RepoHost,
} from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { savedGitMethod } from "@/shared/lib/local-git-picker";
import { isLocalMode } from "@/shared/lib/runtime-env";
import type { UnifiedCase } from "@/shared/types/unified-run";
import { rememberOAuthReturn } from "@/shared/lib/oauth-return";
import { userErrorMessage } from "@/shared/lib/user-error";

import { isLocalRepo, withLocalFolder, type RepoDraft } from "../../lib/wizard-v2";
import { v2Msg } from "./ArtifactConfirmCard";
import { ChoiceIconTile, type ChoiceIconGesture } from "./ChoiceIconTile";
import { HostMark, RepoPicker } from "./RepoPicker";
import { InfoTip, RepoSecretsField } from "./RepoSecretsField";

/** GitHub's repository-name rule, the same one the create route checks. */
const REPO_NAME = /^[A-Za-z0-9._-]{1,100}$/;

// Session key that carries the "Create new" host pick across a sign-in redirect.
const NEW_HOST_KEY = "skynet.submit.repo-new-host.v1";

/** One row of a {@link SearchPick} list. */
type PickOption = { value: string; label: ReactNode; search: string };

/**
 * A dropdown with a search box on top. Repositories can have hundreds of
 * branches and commits, so a plain list is too long to scan.
 *
 * Args:
 *   id: The trigger's id, for its label. The label's id is ``{id}-label``; it
 *     also names the popup and its list.
 *   value: The picked option's value.
 *   display: What the closed trigger shows.
 *   options: The rows, filtered by their ``search`` text.
 *   onPick: Called with the picked row's value.
 */
function SearchPick({
  id,
  value,
  display,
  options,
  onPick,
}: {
  id: string;
  value: string;
  display: ReactNode;
  options: PickOption[];
  onPick: (value: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  // State, not a ref: the popup's portal mounts the list a render after `open`
  // turns true, and the scroll must run again once the list exists.
  const [list, setList] = useState<HTMLDivElement | null>(null);
  // A status that mounts with its text is not announced. A typed letter can open
  // the popup with no match, so the text comes one frame after the popup opens.
  const [live, setLive] = useState(false);
  useEffect(() => {
    if (!open) return;
    const frame = requestAnimationFrame(() => setLive(true));
    return () => {
      cancelAnimationFrame(frame);
      setLive(false);
    };
  }, [open]);
  // A pointer hover marks a row but must not scroll the list under the pointer.
  const hovered = useRef(false);
  const q = query.trim().toLowerCase();
  const shown = q ? options.filter((o) => o.search.toLowerCase().includes(q)) : options;

  const openChange = (next: boolean) => {
    setOpen(next);
    if (next) {
      setQuery("");
      hovered.current = false;
      setActive(
        Math.max(
          0,
          options.findIndex((o) => o.value === value),
        ),
      );
    }
  };
  const mark = (index: number) => {
    hovered.current = false;
    setActive(index);
  };

  const choose = (next: string) => {
    // Picking the current value again keeps it as it is (a branch pick clears the commit).
    if (next !== value) onPick(next);
    setOpen(false);
  };

  // The search text is a dependency too: a new filter keeps row 0 marked, and
  // the list must still scroll back to it after a wheel scroll.
  useEffect(() => {
    if (hovered.current) return;
    list
      ?.querySelector<HTMLElement>(`[data-index="${active}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [active, list, q]);

  return (
    <Popover open={open} onOpenChange={openChange} modal>
      <PopoverTrigger asChild>
        <button
          type="button"
          id={id}
          // The label alone would hide the chosen value from a screen reader.
          aria-labelledby={`${id}-label ${id}`}
          dir="ltr"
          // A select opens on the arrow keys too, not only on Enter and Space.
          // A typed letter opens it with that letter as the search text.
          onKeyDown={(e) => {
            if (open) return;
            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault();
              openChange(true);
            } else if (
              e.key.length === 1 &&
              e.key !== " " &&
              !e.ctrlKey &&
              !e.metaKey &&
              !e.altKey
            ) {
              e.preventDefault();
              openChange(true);
              setQuery(e.key);
              mark(0);
            }
          }}
          className={cn(selectTriggerClass, TOUCH_FIELD, "w-full")}
        >
          <span className="min-w-0 flex-1 truncate text-start">{display}</span>
          <CaretDown
            className={cn(
              "size-4 shrink-0 opacity-50 transition-transform duration-150",
              open && "rotate-180",
            )}
          />
        </button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        sideOffset={4}
        aria-labelledby={`${id}-label`}
        className="flex w-(--radix-popover-trigger-width) min-w-64 flex-col overflow-hidden p-0"
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          inputRef.current?.focus();
        }}
      >
        <div className="flex shrink-0 items-center gap-2 border-b border-border/50 px-3 py-2">
          <MagnifyingGlass className="size-4 shrink-0 text-muted-foreground" />
          <input
            ref={inputRef}
            value={query}
            role="combobox"
            aria-expanded
            aria-controls={`${id}-list`}
            aria-activedescendant={shown[active] ? `${id}-opt-${active}` : undefined}
            aria-label={msg("submit.v2.repo.search_placeholder")}
            onChange={(e) => {
              setQuery(e.target.value);
              mark(0);
            }}
            onKeyDown={(e) => {
              // The Enter that confirms IME input (Japanese, Chinese, Korean) is not a pick.
              // Safari sends it with isComposing false and keyCode 229.
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "ArrowDown") {
                e.preventDefault();
                mark(Math.min(active + 1, shown.length - 1));
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                mark(Math.max(active - 1, 0));
              } else if (e.key === "Home" || e.key === "End") {
                e.preventDefault();
                mark(e.key === "Home" ? 0 : Math.max(shown.length - 1, 0));
              } else if (e.key === "Enter" && shown[active]) {
                e.preventDefault();
                choose(shown[active].value);
              } else if (e.key === "Tab") {
                // The modal popover traps Tab, so Tab closes it, as a select does.
                // The focus goes back to the trigger; the next Tab moves on.
                e.preventDefault();
                openChange(false);
              }
            }}
            placeholder={msg("submit.v2.repo.search_placeholder")}
            autoComplete="off"
            spellCheck={false}
            className="min-h-[44px] flex-1 bg-transparent text-start text-base outline-none placeholder:text-muted-foreground/90 lg:min-h-0 lg:text-sm"
          />
        </div>
        <div
          ref={setList}
          id={`${id}-list`}
          role="listbox"
          aria-labelledby={`${id}-label`}
          className="max-h-60 min-h-0 overflow-y-auto p-1"
        >
          {shown.map((o, i) => (
            <button
              key={o.value}
              id={`${id}-opt-${i}`}
              data-index={i}
              type="button"
              role="option"
              aria-selected={o.value === value}
              tabIndex={-1}
              // Pointer moves only: the browser fires mouseenter when the list
              // scrolls under a still pointer, which would steal the key mark.
              onPointerMove={() => {
                if (i === active) return;
                hovered.current = true;
                setActive(i);
              }}
              onClick={() => choose(o.value)}
              className={cn(
                "flex min-h-[44px] w-full items-center gap-2 rounded-lg px-3 py-1.5 text-start text-sm lg:min-h-0",
                i === active && "bg-accent text-accent-foreground",
              )}
            >
              <span className="min-w-0 flex-1 truncate">{o.label}</span>
              <Check
                className={cn(
                  "size-4 shrink-0 text-primary",
                  o.value === value ? "opacity-100" : "opacity-0",
                )}
              />
            </button>
          ))}
        </div>
        {/* A listbox holds only options, so the empty result is a status that a
            screen reader announces. */}
        <div
          role="status"
          className={cn(
            shown.length === 0 && "px-3 py-6 text-center text-xs text-muted-foreground",
          )}
        >
          {live && shown.length === 0 && msg("submit.v2.repo.no_match")}
        </div>
      </PopoverContent>
    </Popover>
  );
}

/**
 * Monospace for a typed branch or SHA only. An empty field shows its translated
 * placeholder, and Hebrew in the code font looks broken, so it keeps the UI font (SKY-633).
 */
const monoWhenSet = (value: string) => (value ? "font-mono" : "");

// The desktop app's folder bridge (SKY-992). It is missing in a browser and in
// older desktop builds, so every call goes through optional chaining.
declare global {
  interface Window {
    skynetDesktop?: {
      /** Open the native folder picker; null when the user cancels. */
      pickFolder?: () => Promise<string | null>;
      /** Make ~/Documents/Skynet/<name>; null when the name is refused or taken. */
      createFolder?: (name: string) => Promise<string | null>;
      /** Tell the Mac app that the user signed out, so it shows its sign-in step at once. */
      signedOut?: () => Promise<void>;
      /** Open a file inside a picked folder; `reveal` shows it in Finder. False when refused. */
      openFile?: (folder: string, file: string, reveal: boolean) => Promise<boolean>;
    };
  }
}

/** Whether this page can offer a folder on this computer as the run source. */
export function desktopFolderBridge(): boolean {
  return isLocalMode() && typeof window.skynetDesktop?.pickFolder === "function";
}

/**
 * The host to name in the Continue toast: the draft's host, when no repository
 * is picked yet and that host has no linked account. Null when the toast names
 * what is missing instead, also while the accounts load or fail to load.
 * `macGit` is whether the Mac app has a saved git method, which lists GitHub
 * with no link (SKY-1258).
 */
export function unlinkedRepoHost(
  issue: string | null,
  repo: RepoDraft,
  accounts: Pick<ReturnType<typeof useConnectors>, "byProvider" | "loading" | "error">,
  macGit = false,
): RepoHost | null {
  if (issue !== "submit.v2.repo.issue.repository" || isLocalRepo(repo) || !repo.provider) return null;
  if (macGit && repo.provider === "github") return null;
  if (accounts.loading || accounts.error) return null;
  const account = accounts.byProvider(repo.provider);
  return account?.connected === true && account.status !== "invalid" ? null : repo.provider;
}

/**
 * The host the Continue toast names. For GitHub, `readMacGit` (the Mac app's
 * saved git method read; null on the web) runs first, because that method
 * lists GitHub with no link (SKY-1258).
 */
export async function continueRepoHost(
  issue: string | null,
  repo: RepoDraft,
  accounts: Parameters<typeof unlinkedRepoHost>[2],
  readMacGit: (() => Promise<boolean>) | null,
): Promise<RepoHost | null> {
  const host = unlinkedRepoHost(issue, repo, accounts);
  if (host !== "github" || !readMacGit) return host;
  return unlinkedRepoHost(issue, repo, accounts, await readMacGit());
}

/** A commit row: its short SHA, then its title. */
function CommitLabel({ commit }: { commit: RepoCommit }) {
  return (
    // Left to right in the RTL list too, so a row reads as the closed trigger does.
    <span dir="ltr" className="inline-flex max-w-full min-w-0 items-center gap-2 align-middle">
      <span className="font-mono text-xs text-muted-foreground">{commit.sha.slice(0, 7)}</span>
      {commit.title && (
        <span dir="auto" className="truncate">
          {commit.title}
        </span>
      )}
    </span>
  );
}

/** What a new repository's first commit holds: the task, the scorer and the cases. */
export interface RepoSeed {
  objective: string;
  scorerCode: string;
  cases: UnifiedCase[];
}

/**
 * A repository run's target: which GitHub, GitLab or Bitbucket repository, the branch or pinned
 * commit it starts from. The user picks an existing repository or creates
 * a new one on any of the hosts, seeded with the task. The host link lives in
 * Settings; this offers it when it is missing.
 */
export function RepoTargetCard({
  repo,
  onChange,
  issue,
  guided,
  seed,
  localFolders = false,
}: {
  repo: RepoDraft;
  onChange: (repo: RepoDraft) => void;
  /** An i18n key naming what is missing, or null when the target can run. */
  issue: string | null;
  guided: boolean;
  seed: RepoSeed;
  /** The run starts on this computer, so a local folder can be its source (SKY-993). */
  localFolders?: boolean;
}) {
  const t = (key: string, params?: Record<string, string | number>) => v2Msg(key, guided, params);
  const { byProvider, loading } = useConnectors();
  const { openTo: openSettingsTo } = useSettingsModal();
  const isLinked = (target: RepoHost) => {
    const account = byProvider(target);
    return account?.connected === true && account.status !== "invalid";
  };
  // Nothing is preselected: the user (or the agent, through the draft) picks the
  // source and then the host. A draft that already names one opens on it.
  const [source, setSource] = useState<"existing" | "new" | "folder" | "new-folder" | null>(
    isLocalRepo(repo) ? "folder" : repo.repository || repo.provider ? "existing" : null,
  );
  // The bridge exists only in the browser, so the first render matches the server's.
  const [hasBridge, setHasBridge] = useState(false);
  useEffect(() => setHasBridge(desktopFolderBridge()), []);
  const offerFolder = localFolders && hasBridge;
  // A folder source stays in the draft when the run moves to the web, so the
  // run-place block can say why; the card shows no folder panel then.
  const shown =
    (source === "folder" || source === "new-folder") && !offerFolder ? null : source;
  const folderShown = shown === "folder" || shown === "new-folder";
  // offerFolder is false on the server, so window is read only in the browser.
  const canCreateFolder = offerFolder && typeof window.skynetDesktop?.createFolder === "function";
  const [folderName, setFolderName] = useState("");
  const [folderBusy, setFolderBusy] = useState(false);
  const [hostPicked, setHostPicked] = useState<RepoHost | null>(
    repo.provider ?? (repo.repository ? "github" : null),
  );
  const host: RepoHost = hostPicked ?? "github";
  const linked = hostPicked !== null && isLinked(hostPicked);
  // In the Mac app a saved git method lists GitHub with the Mac's own git login,
  // so the pickers need no GitHub link (SKY-1258). Creating a repository still does.
  const [macGit, setMacGit] = useState(false);
  // The read, so a GitHub pick made before it ends waits for it. Null on the web.
  const macGitRead = useRef<Promise<boolean> | null>(null);
  useEffect(() => {
    if (!isLocalMode()) return;
    let cancelled = false;
    const read = savedGitMethod(async () => (await getLocalGitAccess()).selected).then(
      (method) => method !== null,
    );
    macGitRead.current = read;
    void read.then((saved) => {
      if (!cancelled) setMacGit(saved);
    });
    return () => {
      cancelled = true;
    };
  }, []);
  const canList = (target: RepoHost) => isLinked(target) || (macGit && target === "github");
  const listed = hostPicked !== null && canList(hostPicked);
  const reduceMotion = useReducedMotion();
  const [connecting, setConnecting] = useState(false);
  const [branches, setBranches] = useState<string[]>([]);
  const [commits, setCommits] = useState<RepoCommit[]>([]);
  const [newName, setNewName] = useState("");
  const [isPrivate, setIsPrivate] = useState(true);
  const [creating, setCreating] = useState(false);
  const patch = (next: Partial<RepoDraft>) => onChange({ ...repo, ...next });
  // The folder dialogs resolve later; by then the draft can hold other edits.
  const latestRepo = useRef(repo);
  useEffect(() => {
    latestRepo.current = repo;
  }, [repo]);
  /** The draft without a local folder, for a git source. */
  const gitRepo = (): RepoDraft => {
    const { localPath: _localPath, envClashes: _clashes, envChoices: _choices, ...rest } = repo;
    return rest;
  };
  /** Forget a host with no picked repository, so Continue does not ask to link it. */
  const dropUnusedHost = () => {
    if (isLocalRepo(repo) || repo.repository.trim() || !repo.provider) return;
    const { provider: _host, ...rest } = repo;
    onChange(rest);
  };

  // The names in the folder's .env, read again when the folder or the saved
  // secrets change, so the clashes match what the run start imports (SKY-994).
  const folderPath = isLocalRepo(repo) ? (repo.localPath ?? "").trim() : "";
  // A restored or loaded draft can hold secrets with no repository or folder. The
  // field then stays, also after its last secret goes, until a target is picked.
  const hasTarget = Boolean(folderPath || repo.repository.trim());
  const [keepSecrets, setKeepSecrets] = useState(false);
  if (keepSecrets === hasTarget) {
    if (hasTarget) setKeepSecrets(false);
    else if ((repo.secrets?.length ?? 0) > 0) setKeepSecrets(true);
  }
  const [envPreview, setEnvPreview] = useState<LocalEnvPreview | null>(null);
  useEffect(() => {
    if (!folderPath || !offerFolder) {
      setEnvPreview(null);
      return;
    }
    // A new folder must not show the last folder's preview while its own read runs or fails.
    setEnvPreview(null);
    let controller = new AbortController();
    const load = () => {
      controller.abort();
      controller = new AbortController();
      previewLocalEnvSecrets(folderPath, controller.signal)
        .then((preview) => {
          setEnvPreview(preview);
          // Only a read of the file changes the clashes. A missing or failed read
          // keeps a clash the run start found, because that clash still needs a pick.
          if (preview.status !== "found") return;
          const current = latestRepo.current;
          if (!isLocalRepo(current) || (current.localPath ?? "").trim() !== folderPath) return;
          const clashes = preview.entries.filter((entry) => entry.clash).map((entry) => entry.name);
          const choices = Object.fromEntries(
            Object.entries(current.envChoices ?? {}).filter(([name]) => clashes.includes(name)),
          );
          const held = current.envClashes ?? [];
          if (
            held.length === clashes.length &&
            held.every((name, i) => name === clashes[i]) &&
            Object.keys(choices).length === Object.keys(current.envChoices ?? {}).length
          )
            return;
          onChange({ ...current, envClashes: clashes, envChoices: choices });
        })
        .catch(() => {
          // The run start reads the file again and reports a failure there.
        });
    };
    load();
    window.addEventListener(SAVED_SECRETS_CHANGED_EVENT, load);
    return () => {
      controller.abort();
      window.removeEventListener(SAVED_SECRETS_CHANGED_EVENT, load);
    };
    // onChange is a new function on each render; the folder decides what to read.
  }, [folderPath, offerFolder]);

  const pickFolder = async () => {
    setFolderBusy(true);
    try {
      const path = await window.skynetDesktop?.pickFolder?.();
      if (path) onChange(withLocalFolder(latestRepo.current, path));
    } catch {
      toast.error(t("submit.v2.repo.folder.pick_failed"));
    } finally {
      setFolderBusy(false);
    }
  };

  const createFolder = async () => {
    const wanted = folderName.trim();
    if (!wanted) return;
    setFolderBusy(true);
    try {
      const path = await window.skynetDesktop?.createFolder?.(wanted);
      if (!path) throw new Error("folder refused");
      onChange(withLocalFolder(latestRepo.current, path));
      setFolderName("");
      // The pick panel shows the new folder's path.
      setSource("folder");
    } catch {
      toast.error(t("submit.v2.repo.folder.create_failed"));
    } finally {
      setFolderBusy(false);
    }
  };

  // The card opens on "existing" whenever the draft has a host, so a sign-in
  // started under "Create new" saves that view and the card reopens on it.
  useEffect(() => {
    let saved: string | null = null;
    try {
      saved = window.sessionStorage.getItem(NEW_HOST_KEY);
      window.sessionStorage.removeItem(NEW_HOST_KEY);
    } catch {}
    const restored = REPO_HOSTS.find((value) => value === saved);
    if (!restored) return;
    setSource("new");
    setHostPicked(restored);
  }, []);

  const repository = repo.repository.trim();
  useEffect(() => {
    setBranches([]);
    if (!listed || !repository) return;
    let cancelled = false;
    listGithubBranches(repository, host)
      .then((res) => {
        if (!cancelled) setBranches(res.branches);
      })
      .catch(() => {
        // Typing a branch name still works without the list.
      });
    return () => {
      cancelled = true;
    };
  }, [listed, repository, host]);

  const branch = repo.branch.trim();
  useEffect(() => {
    setCommits([]);
    if (!linked || !repository) return;
    let cancelled = false;
    listRepoCommits(repository, branch, host)
      .then((res) => {
        if (!cancelled) setCommits(res.commits);
      })
      .catch(() => {
        // "Latest on the branch" still works without the list.
      });
    return () => {
      cancelled = true;
    };
  }, [linked, repository, host, branch]);
  // A value saved earlier stays selectable when the host list no longer holds it.
  const branchOptions = branch && !branches.includes(branch) ? [branch, ...branches] : branches;
  const commitOptions =
    repo.commit && !commits.some((c) => c.sha === repo.commit)
      ? [{ sha: repo.commit, title: "", date: null }, ...commits]
      : commits;

  // The Mac app has no OAuth app of its own (SKY-986): it copies the link
  // that the user's Skynet account holds. True when the copy worked, false when
  // the account has no link yet, null when the request failed.
  const copyHostedLink = async (target: RepoHost): Promise<boolean | null> => {
    setConnecting(true);
    try {
      const { connected } = await connectLocalRelay(target);
      if (connected) {
        toast.success(msg("submit.v2.repo.relay.connected", { host: HOST_NAMES[target] }));
        window.dispatchEvent(new Event(CONNECTORS_CHANGED_EVENT));
      }
      return connected;
    } catch (err) {
      toast.error(
        userErrorMessage(err, msg("submit.v2.repo.host.connect_failed", { host: HOST_NAMES[target] })),
      );
      return null;
    } finally {
      setConnecting(false);
    }
  };
  // Picking a host that has no linked account starts its sign-in; there is no separate connect card.
  const connect = async (target: RepoHost) => {
    if (loading || connecting || isLinked(target)) return;
    const status = byProvider(target);
    if (status && !status.oauth_available && status.relay_available) {
      // Only a missing link opens Settings on this host's sign-in; a failed request has its own toast.
      if ((await copyHostedLink(target)) === false) openSettingsTo("connectors", target);
      return;
    }
    setConnecting(true);
    try {
      const { authorize_url } = await startConnectorOAuth(target);
      rememberOAuthReturn(`${window.location.pathname}${window.location.search}`);
      if (source === "new") {
        try {
          window.sessionStorage.setItem(NEW_HOST_KEY, target);
        } catch {}
      }
      window.location.assign(authorize_url);
    } catch (err) {
      toast.error(
        userErrorMessage(
          err,
          // GitHub keeps its own wording.
          target === "github"
            ? msg("submit.blackbox.repo.connect_failed")
            : msg("submit.v2.repo.host.connect_failed", { host: HOST_NAMES[target] }),
        ),
      );
      setConnecting(false);
    }
  };

  // A GitHub pick held for the git method read: one at a time, and it signs in
  // only if the card is still mounted on that host and source when the read ends.
  const heldPick = useRef(false);
  const mounted = useRef(true);
  const view = useRef({ host: hostPicked, source, connect });
  useEffect(() => {
    view.current = { host: hostPicked, source, connect };
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  /** Start a host's sign-in, unless the Mac's git lists it for the "existing" source. */
  const pickHost = async (next: RepoHost) => {
    const read = macGitRead.current;
    if (!read || source === "new" || next !== "github") return connect(next);
    if (heldPick.current) return;
    heldPick.current = true;
    try {
      if (await read) return;
    } finally {
      heldPick.current = false;
    }
    const now = view.current;
    if (!mounted.current || now.host !== next || now.source !== source) return;
    // The latest render's connect sees the current links and loading state.
    await now.connect(next);
  };

  const name = newName.trim();
  const nameInvalid = name !== "" && !REPO_NAME.test(name);
  const objective = seed.objective.trim();
  const canCreate = linked && REPO_NAME.test(name) && objective !== "" && !creating;

  const create = async () => {
    setCreating(true);
    try {
      const created = await createGithubRepository(
        {
          name,
          private: isPrivate,
          objective,
          scorer_code: seed.scorerCode.trim() ? seed.scorerCode : null,
          cases: seed.cases.length > 0 ? seed.cases.map((c) => ({ ...c })) : null,
        },
        host,
      );
      patch({
        provider: host,
        repository: created.full_name,
        branch: created.default_branch,
        commit: "",
        // The run pushes candidate branches only to GitHub; on the other hosts it
        // opens a merge request, as for any repository the user already had.
        createdBySkynet: host === "github",
      });
      toast.success(v2Msg("submit.v2.repo.new.created", guided, { name: created.full_name }));
      setNewName("");
      setSource("existing");
    } catch (err) {
      toast.error(userErrorMessage(err, t("submit.v2.repo.new.failed")));
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="flex flex-col gap-5">
      <div role="group" aria-label={t("submit.v2.repo.repository_label")} className="flex flex-col gap-3">
        <SourceCard
          selected={shown === "existing"}
          disabled={folderBusy}
          onSelect={() => {
            if (isLocalRepo(repo)) onChange(gitRepo());
            setSource("existing");
            setHostPicked(repo.provider ?? (repo.repository ? "github" : null));
          }}
          title={t("submit.v2.repo.source.existing")}
          desc={t("submit.v2.repo.source.existing_desc")}
          gesture="open"
          icon={
            <GitBranch
              className="size-5 transition-transform duration-300 ease-out motion-safe:group-hover:-rotate-12 motion-safe:group-hover:scale-110 motion-reduce:transition-none"
              aria-hidden="true"
            />
          }
        />
        <SourceCard
          selected={shown === "new"}
          disabled={folderBusy}
          onSelect={() => {
            if (isLocalRepo(repo)) onChange(gitRepo());
            else dropUnusedHost();
            setSource("new");
            // The user picks the host next; picking the card starts no sign-in.
            setHostPicked(null);
          }}
          title={t("submit.v2.repo.source.new")}
          desc={t("submit.v2.repo.source.new_desc")}
          gesture="add"
          icon={<NewRepoIcon className="size-5" />}
        />
        {offerFolder && (
          <SourceCard
            selected={shown === "folder"}
            disabled={folderBusy}
            // A look at this card keeps the draft; only a host with no picked
            // repository goes, so Continue does not ask to link it.
            onSelect={() => {
              dropUnusedHost();
              setSource("folder");
            }}
            title={t("submit.v2.repo.source.folder")}
            desc={t("submit.v2.repo.source.folder_desc")}
            gesture="open"
            icon={
              <FolderOpen
                className="size-5 transition-transform duration-300 ease-out motion-safe:group-hover:-rotate-12 motion-safe:group-hover:scale-110 motion-reduce:transition-none"
                aria-hidden="true"
              />
            }
          />
        )}
        {canCreateFolder && (
          <SourceCard
            selected={shown === "new-folder"}
            disabled={folderBusy}
            onSelect={() => {
              dropUnusedHost();
              setSource("new-folder");
            }}
            title={t("submit.v2.repo.source.new_folder")}
            desc={t("submit.v2.repo.source.new_folder_desc")}
            gesture="add"
            icon={
              <FolderPlus
                className="size-5 transition-transform duration-300 ease-out motion-safe:group-hover:scale-110 motion-reduce:transition-none"
                aria-hidden="true"
              />
            }
          />
        )}
      </div>

      {folderShown && (
        <motion.div
          key="folder"
          initial={reduceMotion ? false : { opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.22, ease: [0.2, 0.8, 0.2, 1] }}
          className="flex flex-col gap-5"
        >
          {/* The picked folder stays in view: Continue runs on it until a new folder replaces it. */}
          {(shown === "folder" || folderPath) && (
            <div className="flex flex-col gap-3 rounded-xl border border-border p-4">
              <span className="text-sm font-medium text-foreground">
                {t("submit.v2.repo.folder.label")}
              </span>
              <div id="v2-repo-folder-path" aria-live="polite">
                {repo.localPath?.trim() ? (
                  <p dir="ltr" className="break-all text-start font-mono text-sm text-foreground">
                    {repo.localPath}
                  </p>
                ) : (
                  <p className="text-xs text-muted-foreground">{t("submit.v2.repo.folder.none")}</p>
                )}
              </div>
              <Button
                type="button"
                variant="outline"
                onClick={() => void pickFolder()}
                disabled={folderBusy}
                aria-describedby="v2-repo-folder-path"
                className="min-h-11 w-full gap-2"
              >
                <FolderOpen className="size-4" aria-hidden="true" />
                {t("submit.v2.repo.folder.choose")}
              </Button>
            </div>
          )}
          {shown === "new-folder" && (
            <div className="flex flex-col gap-3 rounded-xl border border-border p-4">
              <span className="text-sm font-medium text-foreground">
                {t("submit.v2.repo.folder.new")}
              </span>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="v2-repo-folder-name">
                  {t("submit.v2.repo.folder.new_name_label")}
                </Label>
                <Input
                  id="v2-repo-folder-name"
                  value={folderName}
                  onChange={(e) => setFolderName(e.target.value)}
                  placeholder="my-project"
                  autoComplete="off"
                  spellCheck={false}
                  dir="ltr"
                  className={`${TOUCH_FIELD} ${monoWhenSet(folderName)}`}
                />
              </div>
              <Button
                type="button"
                onClick={() => void createFolder()}
                disabled={folderBusy || !folderName.trim()}
                className="min-h-11 w-full gap-2"
              >
                <FolderPlus className="size-4" aria-hidden="true" />
                {t("submit.v2.repo.folder.create")}
              </Button>
            </div>
          )}
          {folderPath && (envPreview || (repo.envClashes ?? []).length > 0) && (
            <EnvSecrets
              preview={envPreview}
              clashes={repo.envClashes ?? []}
              choices={repo.envChoices ?? {}}
              onChoose={(name, choice) =>
                patch({ envChoices: { ...(repo.envChoices ?? {}), [name]: choice } })
              }
              t={t}
            />
          )}
          {/* Secrets belong to a chosen folder. A restored draft can hold secrets with no
              folder; the field stays so the user can see and remove them. */}
          {(folderPath || keepSecrets) && (
            <RepoSecretsField
              secrets={repo.secrets ?? []}
              onChange={(secrets) => patch({ secrets })}
              t={t}
            />
          )}
        </motion.div>
      )}

      {shown && !folderShown && (
        <motion.div
          key={shown}
          initial={reduceMotion ? false : { opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.22, ease: [0.2, 0.8, 0.2, 1] }}
          className="flex flex-col gap-5"
        >
          <Segmented<RepoHost>
            label={t("submit.v2.repo.host_label")}
            value={hostPicked}
            onChange={(next) => {
              setHostPicked(next);
              // A host pick goes into the draft, so Continue names the host to link.
              // Under "Create new" a look at another host keeps a picked repository.
              if (next !== repo.provider && (source === "existing" || !repo.repository.trim()))
                onChange({
                  ...repo,
                  provider: next,
                  repository: "",
                  branch: "",
                  commit: "",
                  createdBySkynet: false,
                });
              void pickHost(next);
            }}
            className="w-full"
            options={REPO_HOSTS.map((value) => ({
              value,
              label: HOST_NAMES[value],
              icon: <HostMark host={value} size={14} className="size-3.5" />,
              tip: !(source === "new" ? isLinked(value) : canList(value))
                ? msg("submit.v2.repo.host.connect", { host: HOST_NAMES[value] })
                : source === "new"
                  ? msg("submit.v2.repo.host.create_tip", { host: HOST_NAMES[value] })
                  : msg("submit.v2.repo.host.pick_tip", { host: HOST_NAMES[value] }),
            }))}
          />

          {source === "new"
            ? linked && (
                <div className="flex flex-col gap-4 rounded-xl border border-border p-4">
                  <div className="flex flex-col gap-1.5">
                    <div className="flex items-center gap-1">
                      <Label htmlFor="v2-repo-new-name">{t("submit.v2.repo.new.name_label")}</Label>
                      {objective && <InfoTip text={t("submit.v2.repo.new.seed_hint")} />}
                    </div>
                    <Input
                      id="v2-repo-new-name"
                      value={newName}
                      onChange={(e) => setNewName(e.target.value)}
                      placeholder="my-optimized-app"
                      autoComplete="off"
                      spellCheck={false}
                      dir="ltr"
                      aria-invalid={nameInvalid}
                      className={`${TOUCH_FIELD} font-mono`}
                    />
                    {nameInvalid && (
                      <p role="alert" className="text-xs text-destructive">
                        {t("submit.v2.repo.new.name_invalid")}
                      </p>
                    )}
                  </div>
                  <Segmented<"private" | "public">
                    label={t("submit.v2.repo.new.visibility_label")}
                    value={isPrivate ? "private" : "public"}
                    onChange={(value) => setIsPrivate(value === "private")}
                    options={[
                      {
                        value: "private",
                        label: t("submit.v2.repo.new.private"),
                        icon: <Lock className="size-3.5" aria-hidden="true" />,
                      },
                      {
                        value: "public",
                        label: t("submit.v2.repo.new.public"),
                        icon: <Globe className="size-3.5" aria-hidden="true" />,
                      },
                    ]}
                  />
                  {!objective && (
                    <p className="text-xs text-muted-foreground">
                      {t("submit.v2.repo.new.needs_objective")}
                    </p>
                  )}
                  <Button
                    type="button"
                    onClick={() => void create()}
                    disabled={!canCreate}
                    className="min-h-11 w-full gap-2"
                  >
                    {creating ? (
                      <CircleNotch
                        className="size-4 animate-spin motion-reduce:animate-none"
                        aria-hidden="true"
                      />
                    ) : (
                      <HostMark host={host} size={16} className="size-4" />
                    )}
                    {creating ? t("submit.v2.repo.new.creating") : t("submit.v2.repo.new.create")}
                  </Button>
                </div>
              )
            : // With no host account there is nothing to pick from; branch and
              // commit wait for a repository.
              listed && (
                <>
                  <div className="flex flex-col gap-1.5">
                    <span className="text-sm font-medium text-foreground">
                      {t("submit.v2.repo.repository_label")}
                    </span>
                    <RepoPicker
                      key={host}
                      host={host}
                      value={repo.repository}
                      onPick={(picked) =>
                        patch({
                          repository: picked.full_name,
                          branch: picked.default_branch ?? "",
                          commit: "",
                          createdBySkynet: false,
                        })
                      }
                    />
                  </div>

                  {repository && (
                    <div className="grid gap-4 sm:grid-cols-2">
                      <div className="flex flex-col gap-1.5">
                        <Label id="v2-repo-branch-label" htmlFor="v2-repo-branch">
                          {msg("submit.blackbox.repo.branch_label")}
                        </Label>
                        {branchOptions.length > 0 ? (
                          <SearchPick
                            id="v2-repo-branch"
                            value={repo.branch}
                            display={
                              <span className={monoWhenSet(repo.branch)}>
                                {repo.branch || (
                                  <span className="text-muted-foreground">
                                    {msg("submit.blackbox.repo.branch_default")}
                                  </span>
                                )}
                              </span>
                            }
                            options={branchOptions.map((name) => ({
                              value: name,
                              label: (
                                <span dir="ltr" className="font-mono">
                                  {name}
                                </span>
                              ),
                              search: name,
                            }))}
                            onPick={(next) => patch({ branch: next, commit: "" })}
                          />
                        ) : (
                          <Input
                            // Uncontrolled until blur: each patch of another branch drops
                            // the draft files, so a keystroke must not send one. The key
                            // resets the field when the branch changes elsewhere.
                            key={repo.branch}
                            id="v2-repo-branch"
                            defaultValue={repo.branch}
                            onBlur={(e) => {
                              if (e.target.value !== repo.branch) patch({ branch: e.target.value });
                            }}
                            placeholder={msg("submit.blackbox.repo.branch_default")}
                            autoComplete="off"
                            spellCheck={false}
                            dir="ltr"
                            className={`${TOUCH_FIELD} ${monoWhenSet(repo.branch)}`}
                          />
                        )}
                      </div>
                      <div className="flex flex-col gap-1.5">
                        <Label id="v2-repo-commit-label" htmlFor="v2-repo-commit">
                          {t("submit.v2.repo.commit_label")}
                        </Label>
                        <SearchPick
                          id="v2-repo-commit"
                          value={repo.commit}
                          display={
                            repo.commit ? (
                              <CommitLabel
                                commit={
                                  commitOptions.find((c) => c.sha === repo.commit) ?? {
                                    sha: repo.commit,
                                    title: "",
                                    date: null,
                                  }
                                }
                              />
                            ) : (
                              t("submit.v2.repo.commit_placeholder")
                            )
                          }
                          options={[
                            {
                              value: "",
                              label: t("submit.v2.repo.commit_placeholder"),
                              search: t("submit.v2.repo.commit_placeholder"),
                            },
                            ...commitOptions.map((c) => ({
                              value: c.sha,
                              label: <CommitLabel commit={c} />,
                              search: `${c.sha} ${c.title}`,
                            })),
                          ]}
                          onPick={(next) => patch({ commit: next })}
                        />
                      </div>
                    </div>
                  )}
                </>
              )}

          {/* Secrets belong to a chosen repository. A restored draft can hold secrets with no
              repository; the field stays so the user can see and remove them. */}
          {listed && (repository || keepSecrets) && (
            <RepoSecretsField
              secrets={repo.secrets ?? []}
              onChange={(secrets) => patch({ secrets })}
              t={t}
            />
          )}
        </motion.div>
      )}

      {/* Gilad asked to drop the repository hint (SKY-401); the picker already
          says what to type, and the key still blocks Continue. */}
      {issue &&
        issue !== "submit.v2.repo.issue.repository" &&
        // The folder panel's empty state already asks for a folder.
        !(shown === "folder" && issue === "submit.v2.repo.issue.local_path") && (
        <p role="status" className="text-xs text-muted-foreground">
          {/* With no folder card on offer, the user can only go back to a repository. */}
          {t(
            issue === "submit.v2.repo.issue.local_path" && !offerFolder
              ? "submit.v2.run_on.blocked.local_folder"
              : issue,
          )}
        </p>
      )}
    </div>
  );
}

/**
 * What the run start does with the folder's root `.env` file (SKY-994): it
 * saves each pair as a saved secret. A name already saved with another value
 * changes only when the user picks Use .env. Names only; never a value.
 * The clash picks show whatever the preview says: a clash that the run start
 * found later still blocks the run, so its pick must stay on screen.
 */
function EnvSecrets({
  preview,
  clashes,
  choices,
  onChoose,
  t,
}: {
  preview: LocalEnvPreview | null;
  clashes: string[];
  choices: Record<string, "keep" | "use">;
  onChoose: (name: string, choice: "keep" | "use") => void;
  t: (key: string, params?: Record<string, string | number>) => string;
}) {
  const found = preview?.status === "found" ? preview : null;
  const note =
    preview && preview.status !== "found" && preview.status !== "missing" ? (
      <p role="status" className="text-xs text-muted-foreground">
        {t(`submit.v2.repo.env.${preview.status}`)}
      </p>
    ) : null;
  if (clashes.length === 0) {
    if (!found) return note;
    if (found.entries.length === 0 && found.skipped.length === 0) return null;
  }
  const options = [
    { value: "keep" as const, label: t("submit.v2.repo.env.keep") },
    { value: "use" as const, label: t("submit.v2.repo.env.use") },
  ];
  const undecided = clashes.filter((name) => !choices[name]);
  return (
    <div className="flex flex-col gap-3 rounded-xl border border-border p-4">
      <span className="text-sm font-medium text-foreground">{t("submit.v2.repo.env.title")}</span>
      {note}
      {found && found.entries.length > 0 && (
        <p className="text-xs text-muted-foreground">{t("submit.v2.repo.env.intro")}</p>
      )}
      {clashes.length > 0 && (
        <div className="flex flex-col gap-2">
          <p className="text-xs text-muted-foreground">{t("submit.v2.repo.env.clash_intro")}</p>
          <ul className="flex flex-col gap-2">
            {clashes.map((name) => (
              <li key={name} className="flex flex-wrap items-center justify-between gap-2">
                <span dir="ltr" className="font-mono text-sm text-foreground">
                  {name}
                </span>
                <Segmented
                  size="sm"
                  value={choices[name] ?? null}
                  onChange={(choice) => onChoose(name, choice)}
                  options={options}
                  label={t("submit.v2.repo.env.choice_label", { name })}
                />
              </li>
            ))}
          </ul>
          {undecided.length > 0 && (
            <p role="status" className="text-xs text-destructive">
              {t("submit.v2.repo.env.undecided", { names: undecided.join(", ") })}
            </p>
          )}
        </div>
      )}
      {found && found.skipped.length > 0 && (
        <p className="text-xs text-muted-foreground">
          {t("submit.v2.repo.env.skipped", {
            lines: found.skipped
              .map((skip) => (skip.name ? `${skip.line} (${skip.name})` : String(skip.line)))
              .join(", "),
          })}
        </p>
      )}
    </div>
  );
}

/**
 * The "Create a new repository" icon: the app's repository icon with a plus
 * badge, so it pairs with the repository card as FolderPlus pairs with FolderOpen.
 */
function NewRepoIcon({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        "relative inline-flex transition-transform duration-300 ease-out motion-safe:group-hover:scale-110 motion-reduce:transition-none",
        className,
      )}
    >
      <GitBranch className="size-full" />
      {/* GitBranch keeps its bottom-right corner empty and does not mirror in RTL. */}
      <Plus weight="bold" className="absolute right-0 bottom-0 size-[45%]" />
    </span>
  );
}

/**
 * One way to start: a wide pressable row. Hover lifts it, lights a
 * glow under the cursor side and animates its icon; the chosen card keeps a primary
 * border, and its icon tile pops and sends out one ring.
 */
function SourceCard({
  selected,
  onSelect,
  title,
  desc,
  icon,
  gesture,
  disabled = false,
}: {
  selected: boolean;
  onSelect: () => void;
  title: string;
  desc: string;
  icon: ReactNode;
  gesture: ChoiceIconGesture;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onSelect}
      disabled={disabled}
      className={cn(
        "group relative isolate flex min-h-20 flex-1 cursor-pointer items-center gap-4 overflow-hidden rounded-xl border bg-card px-5 py-4 text-start outline-none",
        "transition-[translate,scale,border-color,box-shadow,background-color] duration-300 ease-out motion-reduce:transition-none",
        "hover:-translate-y-0.5 hover:shadow-[0_10px_30px_-12px] hover:shadow-primary-fill/40 active:translate-y-0 active:scale-[0.99] motion-reduce:hover:translate-y-0",
        "focus-visible:ring-[3px] focus-visible:ring-ring/50",
        "disabled:pointer-events-none disabled:opacity-60",
        selected
          ? "border-primary-fill bg-primary-fill/5 shadow-[0_0_0_1px] shadow-primary-fill/40"
          : "border-border hover:border-primary-fill/50",
      )}
    >
      {/* A soft glow that rises from the card's top corner on hover. */}
      <span
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute -top-16 -start-16 -z-10 size-48 rounded-full bg-primary-fill/20 blur-3xl transition-opacity duration-500",
          selected ? "opacity-70" : "opacity-0 group-hover:opacity-100",
        )}
      />
      {/* A light sweep crosses the card once on hover. */}
      <span
        aria-hidden="true"
        className="pointer-events-none absolute inset-y-0 -start-1/2 -z-10 w-1/3 -skew-x-12 bg-gradient-to-r from-transparent via-foreground/[0.06] to-transparent opacity-0 transition-[inset-inline-start,opacity] duration-700 ease-out group-hover:start-[120%] group-hover:opacity-100 motion-reduce:hidden"
      />
      <ChoiceIconTile selected={selected} gesture={gesture}>
        {icon}
      </ChoiceIconTile>
      <span className="flex min-w-0 flex-1 flex-col gap-1">
        <span className="text-sm font-semibold text-foreground">{title}</span>
        <span className="text-xs leading-relaxed text-muted-foreground">{desc}</span>
      </span>
    </button>
  );
}
