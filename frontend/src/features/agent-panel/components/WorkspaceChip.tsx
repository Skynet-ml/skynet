"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { Popover as PopoverPrimitive } from "radix-ui";

import { linkedProblemText } from "@/features/computer-links/linked-chats";
import { openWslFolder, pickOwnFolder, wslSystem } from "@/features/computer-links/wsl-folders";
import { useEngineOn } from "@/features/devices";
import { engineCall, EngineError, engineWatch, openFolder } from "@/features/local-engine";
import type { SshComputer, SshComputersState } from "@/features/local-engine/types";
import { desktopFolderBridge, RepoPicker } from "@/features/submit";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
  moveByMenuKeys,
} from "@/shared/ui/compact-popover-menu";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import {
  Check,
  ClockCounterClockwise,
  Cloud,
  Desktop,
  Devices,
  DownloadSimple,
  FolderOpen,
  GitBranch,
  GithubLogo,
  LinuxLogo,
  Plus,
  X,
} from "@/shared/ui/icons";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { listGithubBranches, type ChatEnvironment } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";

import type { ConversationSummary } from "../lib/conversation-api";
import { useClones } from "../hooks/use-clones";
import { ChatEnvironmentDialog } from "./ChatEnvironmentDialog";
import { CloneRepositoryDialog, cloneStateText } from "./CloneRepositoryDialog";
import { FolderBrowser } from "./FolderBrowser";
import { EnvironmentMenu, type EnvironmentChoice } from "./EnvironmentMenu";
import { ProjectCopies } from "./ProjectCopyDialog";
import { SessionImportDialog } from "./SessionImportDialog";
import {
  workspaceFullName,
  workspaceKey,
  MAX_EXTRA_REPOSITORIES,
  projectOf,
  withExtras,
  workspaceShortName,
  type ChatWorkspace,
  type ExtraRepository,
} from "../lib/chat-workspace";
import { WORKSPACE_ICONS } from "../lib/workspace-icons";
import { CHIP_CLASS } from "./workspace-chip-class";
import { WorktreeControls, type WorktreeChoice } from "./WorktreeControls";
import { menuSeparatorClass } from "@/shared/ui/primitives/menu-surface";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";
import { SearchInput } from "@/shared/ui/search-input";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import { useWait } from "@/shared/hooks/use-wait";

const RECENT_LIMIT = 5;
// The Claude app adds a search field once a list is longer than this.
const SEARCH_FROM = 8;

// A tooltip takes the page's direction, so in an RTL page a path's leading "/"
// moves to its far end. The left-to-right mark keeps the path in LTR order.
const ltrTitle = (workspace: ChatWorkspace) => `‎${workspaceFullName(workspace)}`;

/**
 * Pick the workspaces of the newest chats, for the menu's sections.
 *
 * Args:
 *   chats: The loaded chats.
 *   current: The workspace the chat has now; it shows first, with a check mark.
 *   allowFolder: Whether local folders can show.
 *
 * Returns:
 *   Up to five distinct workspaces, the current one first, then newest chat first.
 */
function recentWorkspaces(
  chats: readonly ConversationSummary[],
  current: ChatWorkspace | null,
  allowFolder: boolean,
): ChatWorkspace[] {
  const seen = new Set(current ? [workspaceKey(current)] : []);
  const recent: ChatWorkspace[] = current ? [current] : [];
  const newest = [...chats].sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt));
  for (const chat of newest) {
    const workspace = chat.workspace;
    if (!workspace || (workspace.provider === "local" && !allowFolder)) continue;
    const key = workspaceKey(workspace);
    if (seen.has(key)) continue;
    seen.add(key);
    // The added repositories and the worktree belong to that chat, not to this one.
    recent.push(projectOf(withExtras(workspace)!));
    if (recent.length === RECENT_LIMIT) break;
  }
  return recent;
}

/**
 * The composer's environment picker: it binds a chat to a local folder or a GitHub repository.
 *
 * Its layout follows the Codex and Claude desktop pickers: one menu, the current choice checked.
 * A local chat works in a folder on this computer or in a GitHub repository; a web chat works
 * only in a GitHub repository. A repository's branch is picked in the branch chip's own menu.
 *
 * With no project the chip names the place where the chat runs, as the Claude app does: this
 * computer, or the cloud for a web chat and for every chat in the web app.
 *
 * `allowFolder` is true only for a local chat; folders also need the desktop bridge, so a
 * browser tab shows only repositories.
 * `chats` are the loaded chats; their workspaces fill the menu's Recent section.
 */
export function WorkspaceChip({
  value,
  onChange: onChangeAll,
  allowFolder,
  chats,
  environment,
  worktrees,
}: {
  value: ChatWorkspace | null;
  onChange: (workspace: ChatWorkspace | null) => void;
  allowFolder: boolean;
  chats: readonly ConversationSummary[];
  /** Only a web chat runs in an environment; without this the menu has no environments. */
  environment?: EnvironmentChoice;
  /** The worktree choice of a chat in a local folder. */
  worktrees?: WorktreeChoice;
}) {
  const [menuOpen, setMenuOpen] = React.useState(false);
  // What the open repository list picks: the chat's own repository, or one more.
  const [picker, setPicker] = React.useState<"own" | "extra" | null>(null);
  const extras = value?.extras ?? [];
  // Another own repository or branch keeps the added repositories.
  const onChange = (next: ChatWorkspace | null) => onChangeAll(withExtras(next, extras));
  const changeExtras = (next: ExtraRepository[]) => onChangeAll(withExtras(value, next));
  const [editedEnvironment, setEditedEnvironment] = React.useState<{
    environment: ChatEnvironment | null;
  } | null>(null);
  // The bridge is on `window`, so read it after mount to keep the server render the same.
  const [bridge, setBridge] = React.useState(false);
  // A paired browser has no folder window, so the folders of the computer show in a dialog.
  const paired = usePairedBrowser();
  const [browsing, setBrowsing] = React.useState(false);
  const [opening, setOpening] = React.useState(false);
  React.useEffect(() => {
    setBridge(desktopFolderBridge());
  }, []);

  const engineOn = useEngineOn();
  // The Linux systems in WSL whose engine is on. Only the open menu follows them.
  const [linux, setLinux] = React.useState<readonly SshComputer[]>([]);
  const followsLinux = menuOpen && engineOn && allowFolder && bridge;
  React.useEffect(() => {
    if (!followsLinux) return;
    return engineWatch<SshComputersState>(
      "sshComputers",
      "watch",
      [],
      ({ computers }) => setLinux(computers.filter(({ wsl, status }) => wsl && status === "connected")),
      () => setLinux([]),
    );
  }, [followsLinux]);

  const latest = React.useRef(value);
  React.useLayoutEffect(() => {
    latest.current = value;
  });
  const pickFolder = async (system?: string) => {
    setMenuOpen(false);
    try {
      const home = system && (await engineCall<string>("sshComputers", "wslHome", system));
      const path = await window.skynetDesktop?.pickFolder?.(...(home ? [home] : []));
      if (!path) return;
      if (!engineOn || (!system && wslSystem(path) === null)) {
        onChange({ provider: "local", repository: null, path });
        return;
      }
      const { folder } = await openWslFolder(path, system);
      // Linux can need seconds to answer. A newer choice of the user stays.
      if (latest.current === value) onChange({ provider: "local", repository: null, path: folder });
    } catch (error) {
      toast.error(
        error instanceof EngineError ? linkedProblemText(error) : msg("submit.v2.repo.folder.pick_failed"),
      );
    }
  };

  const takeFolder = async (folder: string) => {
    setOpening(true);
    try {
      const path = await openFolder(folder);
      setBrowsing(false);
      // The computer can need time to answer. A newer choice of the user stays.
      if (latest.current === value) onChange({ provider: "local", repository: null, path });
    } catch (error) {
      toast.error(error instanceof EngineError ? error.message : msg("submit.v2.repo.folder.pick_failed"));
    } finally {
      setOpening(false);
    }
  };

  const [importFolder, setImportFolder] = React.useState<string | null>(null);
  const pickImportFolder = async () => {
    setMenuOpen(false);
    try {
      const own = value?.provider === "local" ? value.path : null;
      // The import reads the sessions of this computer only, so the folder of a Linux chat asks for another one.
      setImportFolder(own && wslSystem(own) === null ? own : await pickOwnFolder());
    } catch {
      toast.error(msg("submit.v2.repo.folder.pick_failed"));
    }
  };

  const [copying, setCopying] = React.useState(false);
  const [cloning, setCloning] = React.useState(false);
  // The clones that this chat started and did not take or see the end of.
  const [ownClones, setOwnClones] = React.useState<readonly string[]>([]);
  const clones = useClones(engineOn && (cloning || ownClones.length > 0));
  const ownClone = clones.find((clone) => ownClones.includes(clone.id));

  const repository = value && value.provider !== "local" ? value.repository : null;
  // Loaded as soon as a repository is bound: the branch chip names its default branch.
  const shownBranches = useBranches(paired ? null : repository);
  const currentBranch = value?.branch || shownBranches?.main || null;

  const folders = allowFolder && (bridge || paired);
  // Only the open menu reads the chats.
  const recent = menuOpen ? recentWorkspaces(chats, value, folders) : [];
  const localRecent = recent.filter((w) => w.provider === "local");
  const repoRecent = recent.filter((w) => w.provider !== "local");
  const currentKey = value ? workspaceKey(value) : null;
  const onComputer = allowFolder && isLocalMode();
  const PlaceIcon = onComputer ? Desktop : Cloud;
  const placeName = onComputer
    ? msg("agent.workspace.this_computer")
    : msg("sidebar.chats.env_cloud");
  const chipName = value ? workspaceShortName(value) : placeName;
  const ChipIcon = value ? WORKSPACE_ICONS[value.provider] : PlaceIcon;

  const sectionLabel = (text: string) => (
    <div className="px-2.5 pb-1 pt-2 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
      {text}
    </div>
  );
  const recentItem = (workspace: ChatWorkspace) => {
    const RecentIcon = WORKSPACE_ICONS[workspace.provider];
    const current = workspaceKey(workspace) === currentKey;
    return (
      <button
        key={workspaceKey(workspace)}
        type="button"
        title={ltrTitle(workspace)}
        aria-current={current || undefined}
        onClick={() => {
          setMenuOpen(false);
          if (!current) onChange(workspace);
        }}
        className={COMPACT_POPOVER_ITEM_CLASS}
      >
        <RecentIcon className={COMPACT_POPOVER_ICON_CLASS} />
        <span className="min-w-0 flex-1 truncate" dir="auto">
          {workspaceShortName(workspace)}
        </span>
        {current && <Check className="size-3.5 shrink-0 text-foreground" aria-hidden="true" />}
      </button>
    );
  };
  return (
    <>
      {/* Like the Claude app: the project, where the chat runs, then the branch. */}
      <div className="flex min-w-0 flex-wrap items-center gap-0.5">
        <PopoverPrimitive.Root open={menuOpen} onOpenChange={setMenuOpen}>
          <TooltipButton
            side="top"
            tooltip={value ? ltrTitle(value) : msg("agent.workspace.environment")}
          >
            <PopoverPrimitive.Trigger asChild>
              <button
                type="button"
                aria-label={`${msg("agent.workspace.menu_label")}: ${chipName}`}
                className={cn(CHIP_CLASS, menuOpen && "bg-accent/60 text-foreground")}
              >
                <ChipIcon className="size-3.5 shrink-0" aria-hidden="true" />
                <span className="min-w-0 max-w-40 truncate" dir="auto">
                  {chipName}
                </span>
              </button>
            </PopoverPrimitive.Trigger>
          </TooltipButton>
          <PopoverPrimitive.Portal>
            <PopoverPrimitive.Content
              onKeyDown={moveByMenuKeys}
              align="start"
              side="top"
              sideOffset={6}
              collisionPadding={8}
              className={cn(COMPACT_POPOVER_PANEL_CLASS, "min-w-56 max-w-[min(18rem,90vw)] [&>.uppercase]:text-muted-foreground")}
            >
              <SlidingHighlight />
              {/* The place with no project is the first choice, checked when it is the current one. */}
              <button
                type="button"
                aria-current={!value || undefined}
                onClick={() => {
                  setMenuOpen(false);
                  if (value) onChange(null);
                }}
                className={COMPACT_POPOVER_ITEM_CLASS}
              >
                <PlaceIcon className={COMPACT_POPOVER_ICON_CLASS} />
                <span className="min-w-0 flex-1 truncate">{placeName}</span>
                {!value && <Check className="size-3.5 shrink-0 text-foreground" aria-hidden="true" />}
              </button>
              <div role="separator" className={menuSeparatorClass} />
              {folders && (
                <>
                  {sectionLabel(msg("agent.workspace.folders"))}
                  {localRecent.map(recentItem)}
                  {paired && (
                    <button
                      type="button"
                      onClick={() => {
                        setMenuOpen(false);
                        setBrowsing(true);
                      }}
                      className={COMPACT_POPOVER_ITEM_CLASS}
                    >
                      <FolderOpen className={COMPACT_POPOVER_ICON_CLASS} />
                      {msg("agent.workspace.choose_folder")}
                    </button>
                  )}
                </>
              )}
              {folders && bridge && (
                <>
                  <button
                    type="button"
                    onClick={() => void pickFolder()}
                    className={COMPACT_POPOVER_ITEM_CLASS}
                  >
                    <FolderOpen className={COMPACT_POPOVER_ICON_CLASS} />
                    {msg("agent.workspace.choose_folder")}
                  </button>
                  {followsLinux && linux.map(({ environmentId, name }) => (
                    <button
                      key={environmentId}
                      type="button"
                      onClick={() => void pickFolder(environmentId)}
                      className={COMPACT_POPOVER_ITEM_CLASS}
                    >
                      <LinuxLogo className={COMPACT_POPOVER_ICON_CLASS} />
                      <span className="min-w-0 flex-1 truncate">
                        {formatMsg("agent.workspace.choose_linux_folder", { name })}
                      </span>
                    </button>
                  ))}
                  <button
                    type="button"
                    onClick={() => void pickImportFolder()}
                    className={COMPACT_POPOVER_ITEM_CLASS}
                  >
                    <ClockCounterClockwise className={COMPACT_POPOVER_ICON_CLASS} />
                    {msg("agent.session_import.menu")}
                  </button>
                  {engineOn && (
                    <button
                      type="button"
                      onClick={() => {
                        setMenuOpen(false);
                        setCloning(true);
                      }}
                      className={COMPACT_POPOVER_ITEM_CLASS}
                    >
                      <DownloadSimple className={COMPACT_POPOVER_ICON_CLASS} />
                      {msg("agent.clone.menu")}
                    </button>
                  )}
                  {engineOn && value?.provider === "local" && value.path && (
                    <button
                      type="button"
                      onClick={() => {
                        setMenuOpen(false);
                        setCopying(true);
                      }}
                      className={COMPACT_POPOVER_ITEM_CLASS}
                    >
                      <Devices className={COMPACT_POPOVER_ICON_CLASS} />
                      {msg("agent.project_copy.menu")}
                    </button>
                  )}
                </>
              )}
              {/* The repositories and environments belong to the account, which a paired browser does not have. */}
              {!paired && (
                <>
                  {sectionLabel(msg("agent.workspace.repositories"))}
                  {repoRecent.map(recentItem)}
                  <button
                    type="button"
                    onClick={() => {
                      setMenuOpen(false);
                      setPicker("own");
                    }}
                    className={COMPACT_POPOVER_ITEM_CLASS}
                  >
                    <GithubLogo className={COMPACT_POPOVER_ICON_CLASS} />
                    {msg("agent.workspace.choose_repo")}
                  </button>
                  {!allowFolder &&
                    value?.provider === "github" &&
                    extras.length < MAX_EXTRA_REPOSITORIES && (
                      <button
                        type="button"
                        onClick={() => {
                          setMenuOpen(false);
                          setPicker("extra");
                        }}
                        className={COMPACT_POPOVER_ITEM_CLASS}
                      >
                        <Plus className={COMPACT_POPOVER_ICON_CLASS} />
                        {msg("agent.workspace.add_repo")}
                      </button>
                    )}
                  {environment && (
                    <>
                      {sectionLabel(msg("agent.workspace.environment.heading"))}
                      <EnvironmentMenu
                        value={environment.value}
                        onPick={(id) => {
                          setMenuOpen(false);
                          environment.onChange(id);
                        }}
                        onEdit={(edited) => {
                          setMenuOpen(false);
                          setEditedEnvironment({ environment: edited });
                        }}
                      />
                    </>
                  )}
                </>
              )}
              {/* The web chat has no other computer to run on, so its commands cost sandbox time. */}
              {!allowFolder && (
                <p className="max-w-64 px-3 pb-2 pt-1 text-xs text-muted-foreground">
                  {msg("agent.workspace.cloud_cost")}
                </p>
              )}
            </PopoverPrimitive.Content>
          </PopoverPrimitive.Portal>
        </PopoverPrimitive.Root>
        {/* With no project the chip itself names the place. */}
        {value && onComputer && (
          <span className="inline-flex h-9 shrink-0 items-center gap-1.5 px-2 text-xs text-muted-foreground md:h-auto">
            <Desktop className="size-3.5 shrink-0" aria-hidden="true" />
            {placeName}
          </span>
        )}
        {worktrees && onComputer && value?.provider === "local" && (
          <WorktreeControls {...worktrees} value={value} onChange={onChangeAll} />
        )}
        {value && repository && currentBranch && (
          <BranchChip
            key={repository}
            current={currentBranch}
            branches={shownBranches}
            onPick={(name) =>
              // The default branch is stored as none, so the chat follows it if it changes.
              onChange({ ...value, branch: name === shownBranches?.main ? null : name })
            }
          />
        )}
        {extras.map((extra) => (
          <ExtraRepositoryChip
            key={extra.repository}
            extra={extra}
            onBranch={(branch) =>
              changeExtras(extras.map((other) => (other === extra ? { ...extra, branch } : other)))
            }
            onRemove={() => changeExtras(extras.filter((other) => other !== extra))}
          />
        ))}
      </div>
      <Dialog open={picker !== null} onOpenChange={(open) => !open && setPicker(null)}>
        <DialogContent className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg">
          <DialogTitleRow title={msg("agent.workspace.picker_title")} />
          {picker && (
            <RepoPicker
              value=""
              onPick={(repo) => {
                setPicker(null);
                const name = repo.full_name.toLowerCase();
                if (picker === "extra") {
                  if (!extras.some((extra) => extra.repository.toLowerCase() === name))
                    changeExtras([...extras, { repository: repo.full_name, branch: null }]);
                  return;
                }
                onChange({ provider: "github", repository: repo.full_name, path: null });
              }}
            />
          )}
        </DialogContent>
      </Dialog>
      <Dialog open={browsing} onOpenChange={setBrowsing}>
        <DialogContent className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg">
          <DialogTitleRow title={msg("agent.workspace.folder_title")} />
          <FolderBrowser
            environmentId={null}
            disabled={opening}
            pickLabel={msg("agent.workspace.use_folder")}
            onPick={(folder) => void takeFolder(folder)}
          />
        </DialogContent>
      </Dialog>
      {engineOn && (
        <ProjectCopies
          folder={value?.provider === "local" ? (value.path ?? null) : null}
          open={copying}
          onOpenChange={setCopying}
        />
      )}
      {ownClone && !cloning && (
        <button type="button" className={CHIP_CLASS} onClick={() => setCloning(true)}>
          <DownloadSimple className="size-3.5 shrink-0" aria-hidden="true" />
          <span className="truncate" role="status">
            {cloneStateText(ownClone)}
          </span>
        </button>
      )}
      {cloning && (
        <CloneRepositoryDialog
          clones={clones}
          onStarted={(id) => setOwnClones((ids) => [...ids, id])}
          onOpenFolder={(path) => {
            setOwnClones([]);
            setCloning(false);
            onChange({ provider: "local", repository: null, path });
          }}
          onClose={() => {
            setCloning(false);
            // The user saw the end of these, so the chip has no more to say about them.
            const ended = clones.filter((clone) => clone.phase !== "running").map(({ id }) => id);
            setOwnClones((ids) => ids.filter((id) => !ended.includes(id)));
          }}
        />
      )}
      {importFolder && (
        <SessionImportDialog folder={importFolder} onClose={() => setImportFolder(null)} />
      )}
      {environment && editedEnvironment && (
        <ChatEnvironmentDialog
          environment={editedEnvironment.environment}
          onClose={() => setEditedEnvironment(null)}
          onSaved={(saved) => {
            // The user made it for this chat, so the chat takes it.
            if (!editedEnvironment.environment) environment.onChange(saved.id);
          }}
          onArchived={(id) => {
            if (environment.value === id) environment.onChange(null);
          }}
        />
      )}
    </>
  );
}

/** A repository's branches and its default branch. A failed list has no names. */
interface Branches {
  names: string[];
  main: string | null;
  failed?: boolean;
}

/**
 * Load a repository's branches.
 *
 * Args:
 *   repository: The repository, `owner/name`, or null for none.
 *   active: The list is needed now. A failed list loads again when this turns true.
 *
 * Returns:
 *   The branches of this repository, or null while they load.
 */
export function useBranches(repository: string | null, active = true): Branches | null {
  const [list, setList] = React.useState<(Branches & { repo: string }) | null>(null);
  const loaded = list?.repo === repository && !list?.failed;
  React.useEffect(() => {
    if (!repository || !active || loaded) return;
    let gone = false;
    setList(null);
    listGithubBranches(repository)
      .then((res) => {
        if (!gone) setList({ repo: repository, names: res.branches, main: res.default_branch });
      })
      .catch(() => {
        if (!gone) setList({ repo: repository, names: [], main: null, failed: true });
      });
    return () => {
      gone = true;
    };
  }, [repository, active, loaded]);
  return list?.repo === repository ? list : null;
}

/** One added repository of a web chat: its name, its branches, and the way to remove it. */
function ExtraRepositoryChip({
  extra,
  onBranch,
  onRemove,
}: {
  extra: ExtraRepository;
  onBranch: (branch: string | null) => void;
  onRemove: () => void;
}) {
  const branches = useBranches(extra.repository);
  return (
    <BranchChip
      name={extra.repository}
      current={extra.branch || branches?.main || ""}
      branches={branches}
      label={extra.repository}
      // The default branch is stored as none, so the chat follows it if it changes.
      onPick={(name) => onBranch(name === branches?.main ? null : name)}
      onRemove={onRemove}
    />
  );
}

/**
 * The branch chip: it opens the repository's branch list, with a search field for a long list.
 *
 * Args:
 *   current: The branch the chat uses now; it shows checked.
 *   branches: The repository's branches and its default branch, or null while they load.
 *   onPick: Called with the picked branch name.
 *   label: What the branch is for; without it, the chat's branch.
 *   name: An added repository, `owner/name`; the chip shows it before the branch.
 *   onRemove: Removes the added repository from the chat.
 *
 * Returns:
 *   The chip and its menu.
 */
export function BranchChip({
  current,
  branches,
  onPick,
  label = msg("submit.blackbox.repo.branch_label"),
  name: repository,
  onRemove,
}: {
  current: string;
  branches: Branches | null;
  onPick: (name: string) => void;
  label?: string;
  name?: string;
  onRemove?: () => void;
}) {
  const [open, setOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const names = branches?.names ?? [];
  const reading = branches === null;
  // The read begins before the menu opens, so the open menu waits only for the rest of it.
  const began = React.useRef<number | null>(null);
  const [startedAt, setStartedAt] = React.useState<number | null>(null);
  React.useEffect(() => {
    if (reading) began.current = Date.now();
  }, [reading]);
  const wait = useWait({
    key: "github-branches",
    active: open && reading,
    startedAt,
    // A menu that closes before the answer does not say how long a read takes.
    failed: branches === null || !!branches.failed,
  });
  const needle = query.trim().toLowerCase();
  const shown = needle ? names.filter((name) => name.toLowerCase().includes(needle)) : names;
  return (
    <PopoverPrimitive.Root
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) setStartedAt(began.current);
        else setQuery("");
      }}
    >
      <TooltipButton side="top" tooltip={label}>
        <PopoverPrimitive.Trigger asChild>
          <button
            type="button"
            aria-label={current ? `${label}: ${current}` : label}
            className={cn(CHIP_CLASS, open && "bg-accent/60 text-foreground")}
          >
            {repository && (
              <>
                <GithubLogo className="size-3.5 shrink-0" aria-hidden="true" />
                <span className="min-w-0 max-w-32 truncate" dir="ltr">
                  {repository.split("/").pop()}
                </span>
              </>
            )}
            {current && (
              <>
                <GitBranch className="size-3.5 shrink-0" aria-hidden="true" />
                <span className="min-w-0 max-w-32 truncate" dir="ltr">
                  {current}
                </span>
              </>
            )}
          </button>
        </PopoverPrimitive.Trigger>
      </TooltipButton>
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          align="start"
          side="top"
          sideOffset={6}
          collisionPadding={8}
          className={cn(COMPACT_POPOVER_PANEL_CLASS, "min-w-56 max-w-[min(18rem,90vw)]")}
          onKeyDown={moveByMenuKeys}
        >
          <SlidingHighlight />
          {names.length > SEARCH_FROM && (
            <div className="mb-1 border-b border-border/40 p-1.5">
              <SearchInput
                size="sm"
                onClear={() => setQuery("")}
                autoFocus
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder={msg("shared.excel_filter.search_placeholder")}
                aria-label={msg("shared.excel_filter.search_placeholder")}
              />
            </div>
          )}
          <div className="max-h-64 overflow-y-auto edge-fade-y">
            {shown.map((name) => {
              const isCurrent = name === current;
              return (
                <button
                  key={name}
                  type="button"
                  aria-current={isCurrent || undefined}
                  onClick={() => {
                    setOpen(false);
                    setQuery("");
                    if (!isCurrent) onPick(name);
                  }}
                  className={COMPACT_POPOVER_ITEM_CLASS}
                >
                  <GitBranch className={COMPACT_POPOVER_ICON_CLASS} />
                  <span className="min-w-0 flex-1 truncate font-mono text-[0.6875rem]" dir="ltr">
                    {name}
                  </span>
                  {isCurrent && (
                    <Check className="size-3.5 shrink-0 text-foreground" aria-hidden="true" />
                  )}
                </button>
              );
            })}
            {branches === null && !wait && (
              <SkeletonStatus label={msg("submit.blackbox.repo.branch_loading")}>
                {["w-20", "w-32", "w-24"].map((width) => (
                  <div
                    key={width}
                    className={cn(COMPACT_POPOVER_ITEM_CLASS, "pointer-events-none")}
                  >
                    <Bone className="size-3.5 rounded-sm" />
                    <Bone className={cn("h-3", width)} />
                  </div>
                ))}
              </SkeletonStatus>
            )}
            {shown.length === 0 && (branches !== null || wait) && (
              <div role="status" className="px-2.5 py-2 text-sm text-muted-foreground">
                {branches === null ? (
                  <WaitProgress wait={wait} label={msg("submit.blackbox.repo.branch_loading")} />
                ) : (
                  msg(
                    branches.failed
                      ? "agent.workspace.branches_failed"
                      : "app.shell.search.no_matches",
                  )
                )}
              </div>
            )}
          </div>
          {onRemove && (
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                onRemove();
              }}
              className={cn(COMPACT_POPOVER_ITEM_CLASS, "border-t border-border/40")}
            >
              <X className={COMPACT_POPOVER_ICON_CLASS} />
              {msg("agent.workspace.remove_repo")}
            </button>
          )}
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}
