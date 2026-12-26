"use client";

import { PulseOnChange } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { cn } from "@/shared/lib/utils";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
} from "react";
import { useSession } from "next-auth/react";
import {
  Crown,
  Eye,
  Globe,
  Lock,
  PencilSimple,
  ShareNetwork,
  User,
  UserPlus,
  X,
  type Icon,
} from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { toast } from "react-toastify";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { CopyButton } from "@/shared/ui/copy-button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Ghost, Skeleton } from "@/shared/ui/skeleton";
import {
  ApiError,
  searchUsers,
  type GeneralAccess,
  type LinkRole,
  type MemberRole,
  type ShareRole,
} from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { linkState, useLinkedAccountLoad } from "@/shared/hooks/use-linked-account";
import {
  rememberLayout,
  useLayoutHint,
  useRememberedCount,
  useSkeletonRows,
} from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isRefusedValue, userErrorMessage } from "@/shared/lib/user-error";
import { FieldMessage, useFieldError } from "@/shared/ui/field-error";
import { track, TelemetryEvent } from "@/shared/lib/telemetry";
import { sessionIdentity } from "@/shared/lib/session-identity";
import { Label } from "@/shared/ui/primitives/label";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { hostedAppUrl, shareLinkUrl } from "@/shared/lib/share-link";
import { shareDialogPlan, type ShareDialogKind } from "@/shared/lib/share-dialog-plan";
import { LocalShareNotice, LocalVisibilityStatus } from "@/shared/ui/local-share-notice";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { RemovableRow, RowPresence } from "@/shared/ui/list-motion";
import {
  cancelDelete,
  deleteWithUndo,
  saveOverDelete,
  useHeldDeletes,
} from "@/shared/ui/undo-delete";

const ROLE_OPTIONS: MemberRole[] = ["viewer", "editor"];
const LINK_ROLE_OPTIONS: LinkRole[] = ["viewer", "editor"];

// Sentinel value for the per-member role dropdown's "transfer ownership" item
// (not a real role — selecting it opens the transfer confirmation instead).
const TRANSFER_VALUE = "__transfer__";

const ROLE_ICONS: Record<MemberRole, Icon> = { viewer: Eye, editor: PencilSimple };

/** A menu option's icon and text. The closed select shows the same pair. */
function OptionLabel({ icon: OptionIcon, children }: { icon: Icon; children: ReactNode }) {
  return (
    <span className="flex items-center gap-2">
      <OptionIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      {children}
    </span>
  );
}

/** Localised label for a member tier role. */
function roleLabel(role: ShareRole): string {
  if (role === "editor") return msg("share.role.editor");
  if (role === "owner") return msg("share.role.owner");
  return msg("share.role.viewer");
}

/** Localised one-line description of what a member tier role grants. */
function roleDesc(role: ShareRole): string {
  if (role === "editor") return msg("share.role.editor_desc");
  if (role === "owner") return msg("share.role.owner_desc");
  return "";
}

/** The sharing state every shareable object returns: link policy, owner and members. */
export interface ObjectSharingState {
  general_access: GeneralAccess;
  general_role: LinkRole;
  token: string | null;
  owner: string | null;
  members: Array<{ username: string; role: MemberRole }>;
}

/**
 * The sharing API of one object. Runs, datasets and artifacts all share by the
 * same model (owner, viewer/editor members, a link policy, transfer), so one
 * dialog drives them all through this target.
 */
export interface ShareTarget<S extends ObjectSharingState> {
  kind: ShareDialogKind;
  /**
   * The object's id. With it, a dialog that mounts again in the Undo time of a
   * removal still leaves that person out.
   */
  id?: string;
  load: () => Promise<S>;
  put: (body: { general_access: GeneralAccess; general_role?: LinkRole }) => Promise<S>;
  addMember: (body: { username: string; role: MemberRole }) => Promise<S>;
  updateMember: (username: string, body: { role: MemberRole }) => Promise<S>;
  removeMember: (username: string) => Promise<S>;
  transfer: (username: string) => Promise<unknown>;
  /** The app path a link token opens, for example ``/share/{token}``. */
  linkPath: (token: string) => string;
  /** The tiers an "anyone with the link" link may grant; viewer and editor when unset. */
  linkRoles?: LinkRole[];
  /**
   * Where the object lives. In the Mac app, "hosted" marks an item of the
   * linked hosted account: it shares through the hosted proxy, as on the web.
   */
  source?: ApiSource;
}

// The removals that the server did. Their rows stay away until an answer that was
// asked for later: only that one knows if the person was invited again.
const removed = new Set<string>();

/** Show the answer of a sharing request for the object with this key. */
async function takeAnswer<S>(
  objectKey: string,
  request: () => Promise<S>,
  show: (answer: S) => void,
): Promise<void> {
  const before = [...removed].filter((id) => id.startsWith(objectKey));
  show(await request());
  for (const id of before) if (removed.delete(id)) cancelDelete(id);
}

const peopleLayoutKey = (kind: ShareDialogKind) => `share-people:${kind}`;
const linkLayoutKey = (kind: ShareDialogKind) => `share-link:${kind}`;

// The people list is the only scroller, so the invite field and the access rows
// stay in view. A short screen has no space left for that list: there the three
// parts scroll together, under the title.
const SHARE_BODY_CLASS = "flex min-h-0 flex-1 flex-col short-dialog:overflow-y-auto";
const PEOPLE_LIST_CLASS =
  "min-h-0 flex-1 overflow-y-auto px-4 short-dialog:flex-none short-dialog:overflow-visible sm:px-6";

/** The placeholder of a closed select in an access row. */
function SelectBone({ width }: { width: number }) {
  return (
    <div className={TOUCH_FIELD_SM} style={{ width }}>
      <Skeleton height="100%" borderRadius={12} containerClassName="block h-full leading-none" />
    </div>
  );
}

/** The dialog's body while the sharing state loads: the invite field, the people and the access row. */
function ShareSkeleton({
  kind,
  visibilityRow,
  linkRoleSelect,
}: {
  kind: ShareDialogKind;
  visibilityRow: boolean;
  linkRoleSelect: boolean;
}) {
  const people = useSkeletonRows(peopleLayoutKey(kind), 57, 1);
  const hasLink = useLayoutHint<boolean>(linkLayoutKey(kind)) === true;
  return (
    <div className={SHARE_BODY_CLASS}>
      <div
        aria-hidden="true"
        className="shrink-0 space-y-2 border-b border-border/40 px-4 py-4 sm:px-6"
      >
        <Label>{msg("share.invite_label")}</Label>
        <div className="rounded-xl border border-input/90 bg-background/75 px-3">
          <div className={cn("flex items-center", TOUCH_FIELD_SM)}>
            <Skeleton width={140} height={12} containerClassName="leading-none" />
          </div>
        </div>
      </div>
      <div aria-hidden="true" className="shrink-0 px-4 pb-1 pt-3 sm:px-6">
        <p className="text-sm font-medium text-foreground">{msg("share.people_with_access")}</p>
      </div>
      <div className={PEOPLE_LIST_CLASS}>
        <span role="status" className="sr-only">
          {msg("share.loading")}
        </span>
        <div aria-hidden="true">
          {/* The owner comes first, with no select. */}
          {Array.from({ length: people }, (_, row) => (
            <SettingsRow
              key={row}
              icon={User}
              label={<Skeleton width={140} />}
              description={row === 0 ? <Skeleton width={40} /> : undefined}
            >
              {row === 0 ? (
                <span className="text-[0.6875rem]">
                  <Skeleton width={44} />
                </span>
              ) : (
                <SelectBone width={120} />
              )}
            </SettingsRow>
          ))}
        </div>
      </div>
      <div
        aria-hidden="true"
        className="shrink-0 space-y-3 border-t border-border/40 px-4 py-4 sm:px-6"
      >
        {visibilityRow && (
          <SettingsRow
            icon={Lock}
            label={msg("share.visibility.label")}
            description={
              <Ghost>
                <span className="rounded-md box-decoration-clone">{msg("share.visibility.private_desc")}</span>
              </Ghost>
            }
          >
            <SelectBone width={120} />
          </SettingsRow>
        )}
        <SettingsRow
          wide
          icon={hasLink ? Globe : Lock}
          label={msg("share.general_access")}
          description={
            hasLink ? undefined : (
              <Ghost>
                <span className="rounded-md box-decoration-clone">{msg("share.general_access.restricted_desc")}</span>
              </Ghost>
            )
          }
        >
          <SelectBone width={140} />
          {hasLink && linkRoleSelect && <SelectBone width={104} />}
        </SettingsRow>
        {hasLink && (
          <div className="flex items-center rounded-xl border border-input/90 bg-background/75 px-3 any-pointer-coarse:min-h-[46px]">
            <span className="py-2 font-mono text-[0.6875rem]">
              <Skeleton width={180} />
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

/** The copy button of the share link, with a hidden announcement of each copy. */
function ShareLinkCopy({ url }: { url: string }) {
  const [copies, setCopies] = useState(0);
  return (
    <>
      <CopyButton
        text={url}
        ariaLabel={msg("share.copy_link")}
        onCopied={() => setCopies((n) => n + 1)}
        onCopyError={() => toast.error(msg("clipboard.copy_failed"))}
        className="shrink-0 focus-visible:bg-accent focus-visible:ring-0"
      />
      {/* The key makes a new node, so a second copy is announced too. */}
      <span className="sr-only" role="status" aria-live="polite">
        {copies > 0 && <span key={copies}>{msg("share.link_copied")}</span>}
      </span>
    </>
  );
}

/**
 * Drive-style sharing modal for any shareable object. Shares the Settings-modal
 * design language — a bordered ``DialogHeader`` over a padded, scrollable body
 * of :func:`SettingsRow` rows — with a People section (invite by username +
 * per-member role) and a General-access section (Restricted vs Anyone-with-link),
 * plus a copy-link row. ``extraRow`` adds an object-only row above general
 * access (the run's Explore visibility). For an item on this Mac, the Mac app
 * shows only that row, or the hosted-account notice when there is none; an item
 * of the hosted account shares as on the web.
 */
export function ObjectShareDialog<S extends ObjectSharingState>({
  target,
  open: controlledOpen,
  onOpenChange,
  hideTrigger = false,
  triggerClassName,
  extraRow,
}: {
  target: ShareTarget<S>;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  hideTrigger?: boolean;
  triggerClassName?: string;
  extraRow?: (state: S, setState: (next: S) => void) => ReactNode;
}) {
  const { data: session } = useSession();
  const hostedItem = isLocalMode() && target.source === "hosted";
  // Open state is uncontrolled by default (the built-in trigger drives it), but a
  // parent can drive it — a row menu opens this same dialog without rendering
  // the trigger (hideTrigger). Every setOpen() call also notifies that parent.
  const [internalOpen, setInternalOpen] = useState(false);
  const isControlled = controlledOpen !== undefined;
  const open = isControlled ? controlledOpen : internalOpen;
  const setOpen = (next: boolean) => {
    if (!isControlled) setInternalOpen(next);
    onOpenChange?.(next);
  };
  // Each sidebar row mounts a closed dialog, so only an open one reads the link.
  const linkLoad = useLinkedAccountLoad(0, open);
  const linked = linkLoad.account;
  // The Mac app session is a local placeholder, so a hosted item compares
  // against the linked hosted account.
  const me = hostedItem
    ? (linked?.linked ? (linked.email ?? linked.name ?? "") : "").trim().toLowerCase()
    : sessionIdentity(session);
  const [state, setState] = useState<S | null>(null);
  const ownId = useId();
  const objectKey = `share:${target.kind}:${target.source ?? ""}:${target.id ?? ownId}:`;
  const heldId = (username: string) => objectKey + username.trim().toLowerCase();
  const held = useHeldDeletes();
  const members = state?.members.filter((m) => !held.has(heldId(m.username))) ?? [];
  const peopleRef = useRef<HTMLDivElement>(null);
  // Set when the load fails. Clearing it (the retry button, or closing the
  // dialog) runs the load effect again.
  const [loadFailed, setLoadFailed] = useState(false);
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (!open) setLoadFailed(false);
  }
  const [savingAccess, setSavingAccess] = useState(false);
  const [transferTarget, setTransferTarget] = useState<string | null>(null);
  const [transferring, setTransferring] = useState(false);
  // Split the confirm copy around the {name} token so the target username can
  // render emphasized (matching the delete dialog) instead of as plain inline
  // text. The username goes in a <bdi> below so its directionality stays
  // isolated inside the Hebrew sentence. Resolved per-render (not at module
  // scope) so it can't capture a raw key before the message shim has loaded.
  const [transferBodyBefore, transferBodyAfter] = msg("share.transfer.confirm_body").split(
    "{name}",
  );

  // Only the current owner may hand ownership off; a member never sees the
  // option. ``state.owner`` is the structural owner, ``me`` the signed-in caller.
  const isOwner = !!state?.owner && state.owner.toLowerCase() === me;

  const plan = shareDialogPlan(target.kind, isLocalMode(), hostedItem);
  const linkRoles = target.linkRoles ?? LINK_ROLE_OPTIONS;

  const linkPath = state?.token ? target.linkPath(state.token) : null;
  const shareUrl = linkPath ? (hostedItem ? hostedAppUrl(linkPath) : shareLinkUrl(linkPath)) : null;

  // Owner (if present) plus every invited member — drives the header count.
  const accessCount = state ? (state.owner ? 1 : 0) + members.length : 0;
  useRememberedCount(peopleLayoutKey(target.kind), state ? accessCount : null);
  const linkShown = state ? state.general_access === "anyone" : null;
  useEffect(() => {
    if (linkShown !== null) rememberLayout(linkLayoutKey(target.kind), linkShown);
  }, [target.kind, linkShown]);

  const handleOpenChange = (next: boolean) => setOpen(next);

  // Lazy-load the sharing state the first time the dialog opens — whether by the
  // built-in trigger or a controlling parent. An effect catches both; the trigger's
  // click handler alone would miss the externally-driven open.
  const { load } = target;
  useEffect(() => {
    if (open && state === null && !loadFailed && plan.loadSharing) {
      takeAnswer(objectKey, load, setState).catch((err) => {
        setLoadFailed(true);
        toast.error(userErrorMessage(err, msg("share.error")));
      });
    }
  }, [open, state, loadFailed, load, plan.loadSharing, objectKey]);

  const handleAccessChange = async (value: GeneralAccess) => {
    setSavingAccess(true);
    try {
      await takeAnswer(objectKey, () => target.put({ general_access: value }), setState);
      if (value !== "restricted") track(TelemetryEvent.ShareCreated, { kind: target.kind, mode: "link" });
      toast.success(msg("share.access_updated"));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("share.save_failed")));
    } finally {
      setSavingAccess(false);
    }
  };

  const extra = state && extraRow ? extraRow(state, setState) : null;

  // The tier an "anyone with the link" link grants signed-in visitors. Anonymous
  // visitors stay read-only regardless, so this never elevates a bare URL.
  const handleLinkRoleChange = async (role: LinkRole) => {
    setSavingAccess(true);
    try {
      await takeAnswer(
        objectKey,
        () => target.put({ general_access: "anyone", general_role: role }),
        setState,
      );
      toast.success(msg("share.access_updated"));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("share.save_failed")));
    } finally {
      setSavingAccess(false);
    }
  };

  const handleRoleChange = async (username: string, role: MemberRole) => {
    try {
      await takeAnswer(objectKey, () => target.updateMember(username, { role }), setState);
      toast.success(msg("share.member_updated"));
    } catch (err) {
      toast.error(userErrorMessage(err, msg("share.save_failed")));
    }
  };

  // Transfer hands the structural owner off to an existing member; the caller
  // is demoted to editor server-side, so once it lands they can no longer manage
  // — close the dialog and drop cached state so a re-open refetches.
  const handleTransfer = async () => {
    if (!transferTarget) return;
    setTransferring(true);
    try {
      // Invite-as-owner: when the target isn't a grantee yet (picked straight
      // from the invite row), add them first — the backend only hands ownership
      // to an existing member.
      const alreadyMember = members.some(
        (m) => m.username.toLowerCase() === transferTarget.toLowerCase(),
      );
      if (!alreadyMember) {
        await saveOverDelete(heldId(transferTarget), () =>
          target.addMember({ username: transferTarget, role: "editor" }),
        );
      }
      await target.transfer(transferTarget);
      toast.success(msg("share.transfer.success", { name: transferTarget }));
      setTransferTarget(null);
      setOpen(false);
      setState(null);
    } catch (err) {
      toast.error(userErrorMessage(err, msg("share.save_failed")));
      // The invite above can land before a refused transfer, so reload the
      // members to show it. A failed reload keeps the current list.
      takeAnswer(objectKey, load, setState).catch(() => undefined);
    } finally {
      setTransferring(false);
    }
  };

  const handleRemove = (username: string, event: MouseEvent<HTMLElement>) => {
    const id = heldId(username);
    const label = event.currentTarget.getAttribute("aria-label");
    const buttons = () =>
      [...(peopleRef.current?.querySelectorAll<HTMLElement>("button[aria-label]") ?? [])].filter(
        (b) => b.getAttribute("aria-label") === label && !b.closest("[data-leaving]"),
      );
    const at = buttons().indexOf(event.currentTarget);
    const dialog = event.currentTarget.closest<HTMLElement>("[role=dialog]");
    deleteWithUndo({
      id,
      message: formatMsg("share.remove_undo", { name: username }),
      failed: formatMsg("share.remove_failed", { name: username }),
      send: async () => {
        try {
          await target.removeMember(username);
        } catch (err) {
          // Another person removed the access first.
          if (!(err instanceof ApiError && err.code === "share.member_not_found")) throw err;
        }
        removed.add(id);
        // Not the answer's state: another change can be on its way.
        setState(
          (now) => now && { ...now, members: now.members.filter((m) => heldId(m.username) !== id) },
        );
      },
      event,
      // After Undo the row is back in its place; else the next person is there.
      focusAfter: () => (buttons()[at] ?? buttons().at(-1) ?? dialog)?.focus(),
    });
  };

  const handleInvite = async (username: string, role: MemberRole) => {
    // An invite in the Undo time of a removal takes the removal back.
    await saveOverDelete(heldId(username), () =>
      takeAnswer(objectKey, () => target.addMember({ username, role }), setState),
    );
    track(TelemetryEvent.ShareCreated, { kind: target.kind, mode: "member", role });
    toast.success(msg("share.member_added"));
  };

  return (
    <>
      {!hideTrigger && (
        <TooltipButton tooltip={msg("share.button")}>
          <Button
            variant="ghost"
            size="icon-sm"
            className={triggerClassName}
            onClick={() => handleOpenChange(true)}
            aria-label={msg("share.button")}
          >
            <ShareNetwork className="size-4" />
          </Button>
        </TooltipButton>
      )}

      <Dialog open={open} onOpenChange={handleOpenChange}>
        <DialogContent
          className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] overflow-hidden p-0 sm:max-w-lg"
          aria-describedby={undefined}
          // The first Escape closes only the open list of the invite field.
          onEscapeKeyDown={(event) => {
            if ((event.target as Element | null)?.closest?.("[data-list-open]")) {
              event.preventDefault();
            }
          }}
        >
          <div className="flex max-h-[85dvh] flex-col">
            <DialogHeader className="shrink-0 border-b border-border/40 px-4 pb-4 pt-6 sm:px-6">
              <DialogTitle>{msg("share.dialog_title")}</DialogTitle>
            </DialogHeader>

            {plan.showLocalNotice ? (
              plan.showExploreVisibility ? (
                // An item that is only on this Mac cannot be shared, so a run keeps only its Explore row.
                <div className="shrink-0 px-4 py-4 sm:px-6">
                  {extra || (
                    <LocalVisibilityStatus failed={loadFailed} onRetry={() => setLoadFailed(false)} />
                  )}
                </div>
              ) : (
                <LocalShareNotice kind={target.kind} link={linkState(linked, linkLoad.failed)} />
              )
            ) : state === null && loadFailed ? (
              <div className="flex flex-col items-center gap-3 px-6 py-10 text-sm text-muted-foreground">
                <p role="alert">{msg("share.error")}</p>
                <Button variant="outline" size="sm" onClick={() => setLoadFailed(false)}>
                  {msg("share.visibility.retry")}
                </Button>
              </div>
            ) : state === null ? (
              <ShareSkeleton
                kind={target.kind}
                visibilityRow={plan.showExploreVisibility}
                linkRoleSelect={linkRoles.length > 1}
              />
            ) : (
              <div className={SHARE_BODY_CLASS}>
                <div className="shrink-0 border-b border-border/40 px-4 py-4 sm:px-6">
                  <InvitePeople
                    ownerName={state.owner}
                    onInvite={handleInvite}
                    canTransfer={isOwner}
                    onTransfer={setTransferTarget}
                    source={target.source}
                  />
                </div>

                <div className="shrink-0 px-4 pb-1 pt-3 sm:px-6">
                  <p className="text-sm font-medium text-foreground">
                    {msg("share.people_with_access")}
                    <PulseOnChange className="ms-1.5 text-xs font-normal tabular-nums text-muted-foreground">
                      {accessCount}
                    </PulseOnChange>
                  </p>
                </div>

                <div ref={peopleRef} className={PEOPLE_LIST_CLASS}>
                  {state.owner && (
                    <SettingsRow
                      icon={User}
                      label={
                        <span
                          dir="ltr"
                          title={state.owner}
                          className="inline-block max-w-[200px] truncate align-bottom font-mono"
                        >
                          {state.owner}
                        </span>
                      }
                      description={state.owner.toLowerCase() === me ? msg("share.you") : undefined}
                    >
                      <span className="text-[0.6875rem] font-semibold uppercase tracking-widest text-muted-foreground">
                        {msg("share.owner_label")}
                      </span>
                    </SettingsRow>
                  )}

                  <RowPresence>
                    {members.map((member) => (
                      <RemovableRow
                        as="div"
                        key={member.username}
                        className="border-b border-border/40 last:border-b-0"
                      >
                      {member.username === me ? (
                        // The viewer's own row is read-only — you can't change or
                        // remove your own access (that's the owner's call).
                        <SettingsRow
                          icon={User}
                          label={
                            <span
                              dir="ltr"
                              title={member.username}
                              className="inline-block max-w-[200px] truncate align-bottom font-semibold text-foreground"
                            >
                              {member.username}
                            </span>
                          }
                          description={msg("share.you")}
                        >
                          <span className="text-[0.6875rem] font-semibold uppercase tracking-widest text-muted-foreground">
                            {roleLabel(member.role)}
                          </span>
                        </SettingsRow>
                      ) : (
                        <SettingsRow
                          icon={User}
                          label={
                            <span
                              dir="ltr"
                              title={member.username}
                              className="inline-block max-w-[200px] truncate align-bottom font-semibold text-foreground"
                            >
                              {member.username}
                            </span>
                          }
                        >
                          <Select
                            value={member.role}
                            onValueChange={(next) => {
                              if (next === TRANSFER_VALUE) {
                                setTransferTarget(member.username);
                              } else {
                                void handleRoleChange(member.username, next as MemberRole);
                              }
                            }}
                          >
                            <SelectTrigger
                              size="sm"
                              className={cn(TOUCH_FIELD_SM, "min-w-[120px]")}
                              aria-label={msg("share.role.change_aria")}
                            >
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {ROLE_OPTIONS.map((option) => (
                                <SelectItem key={option} value={option}>
                                  <OptionLabel icon={ROLE_ICONS[option]}>
                                    {roleLabel(option)}
                                  </OptionLabel>
                                </SelectItem>
                              ))}
                              {isOwner && (
                                <SelectItem value={TRANSFER_VALUE}>
                                  <OptionLabel icon={Crown}>
                                    {msg("share.transfer.action")}
                                  </OptionLabel>
                                </SelectItem>
                              )}
                            </SelectContent>
                          </Select>
                          <Button
                            variant="ghost"
                            size="icon-sm"
                            className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                            onClick={(event) => handleRemove(member.username, event)}
                            aria-label={msg("share.remove_member_aria")}
                          >
                            <X className="size-3.5" />
                          </Button>
                        </SettingsRow>
                      )}
                      </RemovableRow>
                    ))}
                  </RowPresence>
                </div>

                <div className="shrink-0 space-y-3 border-t border-border/40 px-4 py-4 sm:px-6">
                  {extra}

                  <SettingsRow
                    wide
                    icon={state.general_access === "anyone" ? Globe : Lock}
                    label={msg("share.general_access")}
                    description={
                      state.general_access === "restricted"
                        ? msg("share.general_access.restricted_desc")
                        : undefined
                    }
                  >
                    <div className="flex flex-wrap items-center gap-2 sm:justify-end">
                      <Select
                        value={state.general_access}
                        onValueChange={(next) => handleAccessChange(next as GeneralAccess)}
                        disabled={savingAccess}
                      >
                        <SelectTrigger size="sm" className={cn(TOUCH_FIELD_SM, "min-w-[140px]")}>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="restricted">
                            <OptionLabel icon={Lock}>
                              {msg("share.general_access.restricted")}
                            </OptionLabel>
                          </SelectItem>
                          <SelectItem value="anyone">
                            <OptionLabel icon={Globe}>
                              {msg("share.general_access.anyone")}
                            </OptionLabel>
                          </SelectItem>
                        </SelectContent>
                      </Select>
                      {state.general_access === "anyone" && linkRoles.length > 1 && (
                        // Drive-style: pick the tier the link grants (caps at editor).
                        <Select
                          value={state.general_role}
                          onValueChange={(next) => handleLinkRoleChange(next as LinkRole)}
                          disabled={savingAccess}
                        >
                          <SelectTrigger
                            size="sm"
                            className={cn(TOUCH_FIELD_SM, "min-w-[104px]")}
                            aria-label={msg("share.role.change_aria")}
                          >
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {linkRoles.map((option) => (
                              <SelectItem key={option} value={option}>
                                <OptionLabel icon={ROLE_ICONS[option]}>
                                  {roleLabel(option)}
                                </OptionLabel>
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      )}
                    </div>
                  </SettingsRow>

                  {shareUrl && state.general_access === "anyone" && (
                    // Only an "anyone with the link" link grants access by URL;
                    // in Restricted mode the link is useless to non-members, so
                    // showing it is misleading.
                    <div
                      dir="ltr"
                      className="flex items-center gap-1 rounded-xl border border-input/90 bg-background/75 ps-3 pe-1 backdrop-blur-sm transition-[color,box-shadow,border-color] duration-120 ease-[cubic-bezier(0.2,0.8,0.2,1)] focus-within:border-ring focus-within:ring-[3px] focus-within:ring-ring/50"
                    >
                      <code className="min-w-0 flex-1 truncate py-2 font-mono text-[0.6875rem] text-muted-foreground">
                        {shareUrl}
                      </code>
                      <div aria-hidden className="h-5 w-px shrink-0 bg-border/70" />
                      <ShareLinkCopy url={shareUrl} />
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={transferTarget !== null}
        onOpenChange={(next) => {
          if (!next) setTransferTarget(null);
        }}
        title={msg("share.transfer.confirm_title")}
        description={
          <>
            {transferBodyBefore}
            <bdi className="font-mono font-medium text-foreground">{transferTarget}</bdi>
            {transferBodyAfter}
            {/* A chat's temporary files and folder link are the old owner's; the transfer drops them. */}
            {target.kind === "chat" ? ` ${msg("share.transfer.chat_note")}` : null}
          </>
        }
        cancelLabel={msg("share.transfer.cancel")}
        confirmLabel={msg("share.transfer.confirm_cta")}
        onConfirm={handleTransfer}
        pending={transferring}
      />
    </>
  );
}

/** Username autocomplete + role picker to add a new member grant. */
function InvitePeople({
  ownerName,
  onInvite,
  canTransfer,
  onTransfer,
  source,
}: {
  ownerName: string | null;
  onInvite: (username: string, role: MemberRole) => Promise<void>;
  canTransfer: boolean;
  onTransfer: (username: string) => void;
  source?: ApiSource;
}) {
  const inviteId = useId();
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<string[]>([]);
  const [searching, setSearching] = useState(false);
  const [role, setRole] = useState<MemberRole | typeof TRANSFER_VALUE>("viewer");
  const [inviting, setInviting] = useState(false);
  const { message, messageId, refuse, report, clear, begin, field } = useFieldError();
  const [open, setOpen] = useState(false);
  // No name is active until an arrow key picks one, so Enter still adds the typed name.
  const [activeName, setActiveName] = useState<string | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const lastQuery = useRef("");

  const runSearch = useCallback(
    (prefix: string) => {
      lastQuery.current = prefix;
      if (prefix.trim().length === 0) {
        setResults([]);
        setSearching(false);
        return;
      }
      setSearching(true);
      searchUsers(prefix, source)
        .then((res) => {
          if (lastQuery.current !== prefix) return;
          setResults(res.usernames);
        })
        .catch(() => {
          if (lastQuery.current === prefix) setResults([]);
        })
        .finally(() => {
          if (lastQuery.current === prefix) setSearching(false);
        });
    },
    [source],
  );

  useEffect(() => {
    const id = setTimeout(() => runSearch(query), 200);
    return () => clearTimeout(id);
  }, [query, runSearch]);

  const submit = async (username: string) => {
    const target = username.trim();
    if (target.length === 0 || inviting) return;
    if (ownerName && target === ownerName) {
      refuse(msg("share.cannot_grant_self"));
      return;
    }
    const isCurrent = begin();
    if (role === TRANSFER_VALUE) {
      // Hand ownership off straight from the invite row; the parent confirms,
      // then (if needed) adds the user before transferring.
      onTransfer(target);
      setQuery("");
      setResults([]);
      setOpen(false);
      setRole("viewer");
      return;
    }
    setInviting(true);
    try {
      await onInvite(target, role);
      setQuery("");
      setResults([]);
      setOpen(false);
    } catch (err) {
      const text = userErrorMessage(err, msg("share.save_failed"));
      if (!isCurrent()) toast.error(text);
      else if (isRefusedValue(err)) refuse(text);
      else report(text);
    } finally {
      setInviting(false);
    }
  };

  const options = open && !searching && query.trim().length > 0 ? results : [];
  const listOpen = open && !message && query.trim().length > 0;
  const activeIndex = activeName === null ? -1 : options.indexOf(activeName);
  const listId = `${inviteId}-results`;
  const moveActive = (index: number) => {
    setActiveName(options[index] ?? null);
    listRef.current?.children[index]?.scrollIntoView({ block: "nearest" });
  };

  return (
    // The error takes the line of the role's description, so the dialog does not move.
    <div className="space-y-2 has-[[role=alert]]:[&>p]:hidden">
      <Label htmlFor={inviteId}>{msg("share.invite_label")}</Label>
      <div className="relative" data-list-open={listOpen || undefined}>
        {/* Input, role picker, and add button share one border so they read
            as a single field (Drive-style). The bar owns the focus ring via
            focus-within; each inner control drops its own border/shadow/ring
            so they don't stack chrome inside the bar. */}
        <div
          data-field-bar
          className="flex items-center gap-1 rounded-xl border border-input/90 bg-background/75 ps-3 pe-1 backdrop-blur-sm transition-[color,box-shadow,border-color] duration-120 ease-[cubic-bezier(0.2,0.8,0.2,1)] focus-within:border-ring focus-within:ring-[3px] focus-within:ring-ring/50 has-aria-invalid:border-destructive has-aria-invalid:ring-destructive/20"
        >
          <Input
            {...field}
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActiveName(null);
              // The old names do not answer the new text, and no late answer may bring them back.
              lastQuery.current = e.target.value;
              setSearching(e.target.value.trim().length > 0);
              setOpen(true);
              clear();
            }}
            onFocus={() => setOpen(true)}
            onBlur={() => window.setTimeout(() => setOpen(false), 150)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing) return;
              const arrow = !e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey;
              if (e.key === "Enter") {
                e.preventDefault();
                void submit(options[activeIndex] ?? query);
              } else if (e.key === "Escape") {
                setOpen(false);
              } else if (arrow && e.key === "ArrowDown" && options.length > 0) {
                e.preventDefault();
                moveActive((activeIndex + 1) % options.length);
              } else if (arrow && e.key === "ArrowUp" && options.length > 0) {
                e.preventDefault();
                moveActive(activeIndex <= 0 ? options.length - 1 : activeIndex - 1);
              }
            }}
            role="combobox"
            aria-autocomplete="list"
            aria-expanded={options.length > 0}
            aria-controls={options.length > 0 ? listId : undefined}
            aria-activedescendant={activeIndex >= 0 ? `${listId}-${activeIndex}` : undefined}
            autoComplete="off"
            placeholder={msg("share.invite_placeholder")}
            id={inviteId}
            aria-label={msg("share.invite_label")}
            // Not disabled: a disabled field loses the focus, and a failed invite must keep it.
            readOnly={inviting}
            dir="ltr"
            className={cn(
              TOUCH_FIELD_SM,
              "min-w-0 flex-1 rounded-none border-0 bg-transparent px-0 text-xs shadow-none backdrop-blur-none focus-visible:border-transparent focus-visible:ring-0",
            )}
          />
          <div aria-hidden className="h-5 w-px shrink-0 bg-border/70" />
          <Select
            value={role}
            onValueChange={(next) => setRole(next as MemberRole | typeof TRANSFER_VALUE)}
          >
            <SelectTrigger
              size="sm"
              className={cn(
                TOUCH_FIELD_SM,
                "gap-1 rounded-md border-0 bg-transparent px-2 text-xs shadow-none hover:border-transparent hover:bg-accent/55 hover:shadow-none focus-visible:border-transparent focus-visible:bg-accent/55 focus-visible:ring-0 data-[state=open]:border-transparent data-[state=open]:bg-accent/60 data-[state=open]:shadow-none",
              )}
              aria-label={msg("share.role.change_aria")}
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ROLE_OPTIONS.map((option) => (
                <SelectItem key={option} value={option}>
                  <OptionLabel icon={ROLE_ICONS[option]}>{roleLabel(option)}</OptionLabel>
                </SelectItem>
              ))}
              {canTransfer && (
                <SelectItem value={TRANSFER_VALUE}>
                  <OptionLabel icon={Crown}>{msg("share.transfer.action")}</OptionLabel>
                </SelectItem>
              )}
            </SelectContent>
          </Select>
          <Button
            variant="ghost"
            size="icon-xs"
            onClick={() => void submit(query)}
            disabled={inviting || query.trim().length === 0}
            aria-label={msg("share.invite")}
            className="shrink-0 text-muted-foreground hover:text-foreground focus-visible:bg-accent focus-visible:text-foreground focus-visible:ring-0"
          >
            {inviting ? (
              <Spinner />
            ) : (
              <UserPlus className="size-4" />
            )}
          </Button>
        </div>
        {listOpen && (
          <div className="absolute inset-x-0 top-full z-30 mt-2 max-h-48 overflow-y-auto rounded-md border border-border/70 bg-popover shadow-[var(--shadow-float)]">
            {searching ? (
              <div className="flex items-center gap-2 px-3 py-2 text-xs text-muted-foreground">
                <Spinner className="size-3.5" />
                {msg("share.searching")}
              </div>
            ) : results.length === 0 ? (
              <EmptyState
                variant="compact"
                title={msg("share.no_results")}
                className="gap-1 px-3 py-3"
              />
            ) : (
              <ul
                ref={listRef}
                id={listId}
                role="listbox"
                aria-label={msg("share.invite_label")}
                className="py-1"
              >
                {results.map((name, index) => (
                  <li
                    key={name}
                    id={`${listId}-${index}`}
                    role="option"
                    aria-selected={index === activeIndex}
                    dir="ltr"
                    onMouseDown={(e) => {
                      e.preventDefault();
                      void submit(name);
                    }}
                    className={cn(
                      "flex w-full cursor-pointer items-center px-3 py-1.5 text-start font-mono text-xs hover:bg-accent/60",
                      index === activeIndex && "bg-accent",
                    )}
                  >
                    {name}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
      {role !== TRANSFER_VALUE && roleDesc(role) ? (
        <p className="text-xs text-muted-foreground">{roleDesc(role)}</p>
      ) : null}
      {(message || role === TRANSFER_VALUE || !roleDesc(role)) && (
        <FieldMessage id={messageId} message={message} />
      )}
    </div>
  );
}
