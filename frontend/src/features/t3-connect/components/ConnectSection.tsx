"use client";

import * as React from "react";

import { useBroadcastOn } from "@/features/broadcast-mode";
import { useEngineOn } from "@/features/devices";
import type { ConnectAccess, ConnectDevice, ConnectLink, ConnectState, JoinRequest } from "@/features/local-engine/types";
import { ManagedNote, useManagedPolicy } from "@/features/managed-policy";
import { setDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { CopyButton } from "@/shared/ui/copy-button";
import { Bell, Clock, Cloud, Desktop, DeviceMobile, Globe, LinkSimple, Lock, User } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { PrefSwitch } from "@/shared/ui/pref-rows";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SETTINGS_ICON_CLASS, SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { Bone } from "@/shared/ui/skeleton";

import { type Connect, useConnect } from "../hooks/use-connect";
import { AccessItem } from "./AccessItem";
import { GuestLinksSetting } from "./GuestLinksSetting";
import { JoinDialog } from "./JoinDialog";

/** What the person confirms. */
type Ask =
  | { kind: "tunnel" | "publish" | "hold"; access: ConnectAccess }
  | { kind: "end"; access: ConnectAccess }
  | { kind: "download"; access: ConnectAccess }
  | { kind: "device"; device: ConnectDevice };

const deviceName = ({ label, os }: ConnectDevice) => label ?? os ?? msg("phone_access.device");

function askText(ask: Ask, service: string): { title: string; description: string; confirm: string } {
  switch (ask.kind) {
    case "tunnel":
      return {
        title: msg("t3_connect.tunnel.on_title"),
        description: msg("t3_connect.tunnel.on_body", { service }),
        confirm: msg("t3_connect.turn_on"),
      };
    case "publish":
      return {
        title: msg("t3_connect.publish.on_title"),
        description: msg("t3_connect.publish.on_body", { service }),
        confirm: msg("t3_connect.turn_on"),
      };
    case "hold":
      return {
        title: msg("t3_connect.hold.on_title"),
        description: msg("t3_connect.hold.on_body", { service }),
        confirm: msg("t3_connect.turn_on"),
      };
    case "end":
      return {
        title: msg("t3_connect.end_title"),
        description: msg("t3_connect.end_body"),
        confirm: msg("t3_connect.turn_off"),
      };
    case "download":
      return {
        title: msg("t3_connect.download_title"),
        description: msg("t3_connect.download_body"),
        confirm: msg("t3_connect.download"),
      };
    case "device":
      return {
        title: msg("phone_access.remove_title"),
        description: msg("t3_connect.remove_body", { name: deviceName(ask.device) }),
        confirm: msg("phone_access.remove"),
      };
  }
}

/** All the values of now, because the service gets them together. */
const accessOf = (link: ConnectLink | null): ConnectAccess => ({
  tunnel: link?.tunnel ?? false,
  publish: link?.publish ?? false,
  ...(link && link.holdWebhooks !== null && { holdWebhooks: link.holdWebhooks }),
});

function SignIn({ state, connect, blocked }: { state: ConnectState; connect: Connect; blocked: boolean }) {
  const { signIn } = state;
  if (signIn.status === "waiting")
    return (
      <div
        role="group"
        aria-label={msg("t3_connect.sign_in")}
        className="mt-2 flex min-w-0 flex-col gap-3 border border-border/60 px-4 py-3"
      >
        <p className="text-xs text-pretty text-muted-foreground">
          {msg("t3_connect.code_hint", { host: state.signInHost ?? "" })}
        </p>
        <p dir="ltr" className="text-center font-mono text-lg text-foreground">
          {signIn.code}
        </p>
        <div className="flex flex-wrap justify-end gap-2">
          <Button size="sm" variant="ghost" onClick={() => void connect.cancelSignIn()}>
            {msg("phone_access.cancel")}
          </Button>
          <Button size="sm" asChild>
            <a href={signIn.url} target="_blank" rel="noopener noreferrer">
              {msg("t3_connect.open_page")}
            </a>
          </Button>
        </div>
      </div>
    );
  const signedIn = signIn.status === "signed_in";
  return (
    <SettingsRow
      icon={User}
      label={signedIn ? (signIn.account ?? msg("t3_connect.signed_in")) : msg("t3_connect.account")}
      description={
        signedIn
          ? `${msg(state.link ? "t3_connect.sign_out_hint" : "t3_connect.signed_in_hint")} ${msg("t3_connect.sign_out_links")}`
          : msg("t3_connect.sign_in_hint", { host: state.signInHost ?? "" })
      }
    >
      {signedIn ? (
        <Button size="sm" variant="ghost" disabled={connect.changing} onClick={() => void connect.signOut()}>
          {msg("t3_connect.sign_out")}
        </Button>
      ) : (
        <Button
          size="sm"
          variant="outline"
          disabled={connect.changing || blocked}
          onClick={() => void connect.signIn()}
        >
          {msg("t3_connect.sign_in")}
        </Button>
      )}
    </SettingsRow>
  );
}

function reachText({ reach }: ConnectLink): string {
  if (!reach) return msg("t3_connect.reach.unknown");
  const time = formatRelativeTime(reach.checkedAt);
  return msg(reach.status === "reachable" ? "t3_connect.reach.yes" : "t3_connect.reach.no", { time });
}

function Section() {
  const connect = useConnect();
  const { state, changing } = connect;
  const link = state?.link ?? null;
  const policy = useManagedPolicy("limits.connect");
  // On a shared screen no account, address, code or device shows.
  const covered = useBroadcastOn();
  const [ask, setAsk] = React.useState<Ask | null>(null);
  const { joinNotices } = useDevicePrefs();
  const [review, setReview] = React.useState<JoinRequest | null>(null);
  // The dialog keeps its text while it closes.
  const [shown, setShown] = React.useState<Ask | null>(null);
  const open = (next: Ask) => {
    setAsk(next);
    setShown(next);
  };
  const save = async (access: ConnectAccess) => {
    const result = await connect.setAccess(access);
    if (result === "download") open({ kind: "download", access });
    else if (result === "done") setAsk(null);
  };
  const confirm = async () => {
    if (!ask) return;
    if (ask.kind === "device") {
      if ((await connect.revokeDevice(ask.device.id)) === "done") setAsk(null);
    } else await save(ask.kind === "download" ? { ...ask.access, download: true } : ask.access);
  };
  // On needs the service. Off always works, so that nobody stays reachable by accident.
  const canTurnOn = state !== null && state.configured && state.signIn.status === "signed_in" && !policy;
  const locked = (on: boolean) => changing || (!on && !canTurnOn);
  const now = accessOf(link);
  const turn = (kind: "tunnel" | "publish", on: boolean) => {
    const access = { ...now, [kind]: on };
    if (on) open({ kind, access });
    else if (!access.tunnel && !access.publish) open({ kind: "end", access });
    else void save(access);
  };
  const text = shown && askText(shown, state?.service ?? "");

  return (
    <section aria-labelledby="settings-t3-connect" className="border-t border-border/40 pt-4">
      <SettingsHeading icon={Cloud} id="settings-t3-connect">
        {msg("t3_connect.title")}
      </SettingsHeading>
      <p className="mt-0.5 ps-7 text-xs text-pretty text-muted-foreground">{msg("t3_connect.description")}</p>
      {connect.failed ? (
        <InlineErrorRow
          className="mt-3"
          message={msg("t3_connect.error.load")}
          action={<RetryIconButton label={msg("notifications.retry")} onClick={connect.retry} />}
        />
      ) : !state ? (
        <Bone className="ms-7 mt-3 h-4 w-48" />
      ) : (
        <>
          {!state.configured && (
            <p role="status" className="mt-3 ps-7 text-sm text-pretty text-foreground">
              {msg("t3_connect.not_set_up")} {msg("t3_connect.not_set_up.effect")}
            </p>
          )}
          {policy && <ManagedNote policy={policy} className="ps-7 pt-3" />}
          {covered && (state.configured || link) && (
            <p className="mt-3 ps-7 text-xs text-muted-foreground">{msg("broadcast_mode.hidden")}</p>
          )}
          {state.configured && !covered && (
            <SignIn state={state} connect={connect} blocked={policy !== null} />
          )}
          {state.configured && state.signIn.status === "signed_in" && (
            <PrefSwitch
              icon={Bell}
              label={msg("t3_connect.join.notices")}
              description={msg("t3_connect.join.notices.hint")}
              checked={joinNotices}
              onChange={(on) => setDevicePrefs({ joinNotices: on })}
            />
          )}
          {!covered && state.joining.length > 0 && (
            <div className="ps-7">
              <p id="t3-connect-joining" className="text-sm text-foreground">
                {msg("t3_connect.join.list")}
              </p>
              <ul aria-labelledby="t3-connect-joining">
                {state.joining.map((request) => (
                  <li key={request.id} className="flex items-center gap-3 py-2">
                    <Desktop className={SETTINGS_ICON_CLASS} aria-hidden="true" />
                    <div className="min-w-0 flex-1">
                      <p dir="auto" className="truncate text-sm text-foreground">
                        {request.name}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {request.waits
                          ? msg("t3_connect.join.system", { system: request.system, version: request.version })
                          : msg("t3_connect.join.allowed")}
                      </p>
                    </div>
                    {request.waits && (
                      <Button
                        size="sm"
                        variant="outline"
                        aria-label={msg("t3_connect.join.review_name", { name: request.name })}
                        onClick={() => setReview(request)}
                      >
                        {msg("t3_connect.join.review")}
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {review && !covered && (
            <JoinDialog
              opened={review}
              now={state.joining.find(({ id }) => id === review.id)}
              connect={connect}
              onClose={() => setReview(null)}
            />
          )}
          {(state.configured || link) && (
            <>
              {link?.revoked && (
                <InlineErrorRow
                  className="mt-3"
                  message={msg("t3_connect.revoked")}
                  action={
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={changing || !canTurnOn}
                      onClick={() => void save(now)}
                    >
                      {msg("t3_connect.link_again")}
                    </Button>
                  }
                />
              )}
              <PrefSwitch
                icon={Globe}
                label={msg("t3_connect.tunnel")}
                description={msg("t3_connect.tunnel.hint")}
                checked={now.tunnel}
                disabled={locked(now.tunnel)}
                onChange={(on) => turn("tunnel", on)}
              />
              {link?.tunnel && !covered && (
                <SettingsRow icon={LinkSimple} label={msg("t3_connect.address")} description={reachText(link)}>
                  <Button size="sm" variant="ghost" disabled={changing} onClick={() => void connect.check()}>
                    {msg("t3_connect.check")}
                  </Button>
                  {link.address && (
                    <CopyButton
                      text={link.address}
                      ariaLabel={msg("t3_connect.copy_address")}
                      copiedAriaLabel={msg("outside_apps.copied")}
                    />
                  )}
                </SettingsRow>
              )}
              {link?.tunnel && (
                <PrefSwitch
                  icon={Lock}
                  label={msg("t3_connect.approve")}
                  description={msg("t3_connect.approve.hint")}
                  checked={state.approveDevices}
                  disabled={changing || policy !== null}
                  onChange={(on) => void connect.setDeviceApproval(on)}
                />
              )}
              {link?.tunnel && link.holdWebhooks !== null && (
                <PrefSwitch
                  icon={Clock}
                  label={msg("t3_connect.hold")}
                  description={msg("t3_connect.hold.hint")}
                  checked={link.holdWebhooks}
                  disabled={locked(link.holdWebhooks)}
                  onChange={(on) => {
                    const access = { ...now, holdWebhooks: on };
                    if (on) open({ kind: "hold", access });
                    else void save(access);
                  }}
                />
              )}
              <PrefSwitch
                icon={Bell}
                label={msg("t3_connect.publish")}
                description={msg("t3_connect.publish.hint")}
                checked={now.publish}
                disabled={locked(now.publish)}
                onChange={(on) => turn("publish", on)}
              />
              {link?.publish && (
                <PrefSwitch
                  icon={DeviceMobile}
                  label={msg("t3_connect.live")}
                  description={msg("t3_connect.live.hint")}
                  checked={link.liveActivities}
                  disabled={locked(link.liveActivities)}
                  onChange={(on) => void connect.setLiveActivities(on)}
                />
              )}
            </>
          )}
          {!covered && state.waiting.length + state.trusted.length > 0 && (
            <RowList className="ps-7">
              {state.waiting.map((device) => (
                <RemovableRow key={device.id}>
                  <AccessItem
                    icon={DeviceMobile}
                    name={deviceName(device)}
                    detail={msg("t3_connect.waiting", { code: device.code })}
                    removeLabel={msg("t3_connect.refuse", { name: deviceName(device) })}
                    onRemove={() => void connect.refuseDevice(device.id)}
                  >
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={changing}
                      onClick={() => void connect.approveDevice(device.id)}
                    >
                      {msg("t3_connect.approve_device")}
                    </Button>
                  </AccessItem>
                </RemovableRow>
              ))}
              {state.trusted.map((device) => (
                <RemovableRow key={device.id}>
                  <AccessItem
                    icon={DeviceMobile}
                    name={deviceName(device)}
                    detail={msg("t3_connect.approved")}
                    removeLabel={msg("phone_access.remove_aria", { name: deviceName(device) })}
                    onRemove={() => open({ kind: "device", device })}
                  />
                </RemovableRow>
              ))}
            </RowList>
          )}
          <GuestLinksSetting canTurnOn={!policy && link?.tunnel === true && !link.revoked} hideNames={covered} />
        </>
      )}
      {shown && text && (
        <ConfirmDialog
          open={ask !== null}
          onOpenChange={(next) => !next && setAsk(null)}
          title={text.title}
          description={text.description}
          confirmLabel={text.confirm}
          cancelLabel={msg("phone_access.cancel")}
          variant={shown.kind === "device" || shown.kind === "end" ? "danger" : "default"}
          pending={changing}
          pendingName="t3-connect"
          onConfirm={() => void confirm()}
        />
      )}
    </section>
  );
}

/** The link of this computer with T3 Connect. Nothing while the engine is off. */
export function ConnectSection() {
  return useEngineOn() ? <Section /> : null;
}
