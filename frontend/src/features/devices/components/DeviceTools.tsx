"use client";

import * as React from "react";

import type {
  DeviceAction,
  DeviceDetail,
  DeviceOrientation,
  DevicePermission,
  DeviceTarget,
  DeviceToggle,
} from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { Disclosure } from "@/shared/ui/disclosure";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Switch } from "@/shared/ui/primitives/switch";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { Segmented } from "@/shared/ui/segmented";
import { Bone } from "@/shared/ui/skeleton";

import { useDeviceLog, type DeviceControls } from "../hooks/use-device-controls";

const TEXT_SIZES = ["small", "default", "large", "extra-large"] as const;
const COLOR_FILTERS = ["none", "grayscale", "red-green", "green-red", "blue-yellow"] as const;
const ORIENTATIONS = ["portrait", "landscape_left", "landscape_right", "portrait_upside_down"] as const;
const IOS_TOGGLES: readonly DeviceToggle[] = [
  "reduceMotion",
  "increaseContrast",
  "reduceTransparency",
  "showBorders",
  "voiceOver",
];
const ANDROID_TOGGLES: readonly DeviceToggle[] = ["reduceMotion", "networkEnabled"];
const PERMISSIONS: Record<"ios" | "android", readonly DevicePermission[]> = {
  ios: [
    "camera",
    "microphone",
    "photos",
    "contacts",
    "calendar",
    "reminders",
    "location",
    "notifications",
    "motion",
    "media-library",
    "faceid",
  ],
  android: ["camera", "microphone", "photos", "contacts", "calendar", "location", "notifications", "motion"],
};
const PLACES = [
  { id: "san_francisco", latitude: 37.7749, longitude: -122.4194 },
  { id: "new_york", latitude: 40.7128, longitude: -74.006 },
  { id: "london", latitude: 51.5074, longitude: -0.1278 },
  { id: "stockholm", latitude: 59.3293, longitude: 18.0686 },
  { id: "tokyo", latitude: 35.6762, longitude: 139.6503 },
] as const;

/** An address with its own scheme, as `https:` or the scheme of an app. */
const URL_SHAPE = /^[a-z][a-z0-9+.-]*:\S+$/i;

function numberIn(text: string, limit: number): number | null {
  const value = Number(text);
  return text.trim() !== "" && Number.isFinite(value) && Math.abs(value) <= limit ? value : null;
}

/** The tools of one running device: its app, settings, place, permissions and log. */
export function DeviceTools({
  target,
  controls,
  frames,
  onFrames,
}: {
  target: DeviceTarget;
  controls: DeviceControls;
  /** The names of the things on the screen show over the picture. */
  frames: boolean;
  onFrames: (shown: boolean) => void;
}) {
  const ios = target.platform === "ios";
  const [open, setOpen] = React.useState<string | null>("settings");
  const log = useDeviceLog(ios && open === "log" ? target : null);
  const { detail, failed, busy, act, reload } = controls;
  const front = log.appId === undefined ? (detail?.foregroundApp?.appId ?? null) : log.appId;

  if (failed)
    return (
      <InlineErrorRow
        title={msg("devices.tools_failed")}
        message={msg("devices.failed_hint")}
        action={
          <Button variant="outline" size="xs" onClick={reload}>
            {msg("devices.retry")}
          </Button>
        }
      />
    );
  if (!detail)
    return (
      <div role="status" aria-label={msg("devices.tools_loading")} className="flex flex-col gap-3">
        {[0, 1, 2, 3].map((row) => (
          <Bone key={row} className="h-8 w-full" />
        ))}
      </div>
    );

  const sections: Array<{ id: string; label: string; body: React.ReactNode }> = [
    {
      id: "settings",
      label: msg("devices.tools_settings"),
      body: <DeviceSettingRows ios={ios} detail={detail} busy={busy} act={act} />,
    },
    { id: "app", label: msg("devices.tools_app"), body: <AppTools front={front} busy={busy} act={act} /> },
    {
      id: "elements",
      label: msg("devices.tools_elements"),
      body: (
        <Row label={msg("devices.tools_elements_show")}>
          <Switch checked={frames} onCheckedChange={onFrames} aria-label={msg("devices.tools_elements_show")} />
        </Row>
      ),
    },
    { id: "place", label: msg("devices.tools_place"), body: <PlaceTools ios={ios} busy={busy} act={act} /> },
    {
      id: "permissions",
      label: msg("devices.tools_permissions"),
      body: <PermissionTools ios={ios} front={front} busy={busy} act={act} />,
    },
    ...(ios
      ? [
          {
            id: "push",
            label: msg("devices.tools_push"),
            body: <PushTools front={front} busy={busy} act={act} />,
          },
          { id: "log", label: msg("devices.tools_log"), body: <Log entries={log.entries} /> },
        ]
      : []),
  ];
  return (
    <div className="flex flex-col gap-1">
      {sections.map(({ id, label, body }) => (
        <Disclosure
          key={id}
          id={`device-tools-${id}`}
          label={label}
          open={open === id}
          onOpenChange={(shown) => setOpen(shown ? id : null)}
        >
          <div className="flex flex-col gap-3 pb-3">{body}</div>
        </Disclosure>
      ))}
    </div>
  );
}

interface ToolProps {
  busy: boolean;
  act: (action: DeviceAction) => Promise<boolean>;
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-h-8 items-center justify-between gap-3">
      <span className="min-w-0 text-[13px]">{label}</span>
      {children}
    </div>
  );
}

function Choice<T extends string>({
  label,
  value,
  options,
  disabled,
  onChange,
}: {
  label: string;
  value: T | undefined;
  options: ReadonlyArray<{ value: T; label: string }>;
  disabled: boolean;
  onChange: (value: T) => void;
}) {
  return (
    <Select value={value ?? ""} disabled={disabled} onValueChange={(next) => onChange(next as T)}>
      <SelectTrigger size="sm" className="w-36 shrink-0" aria-label={label}>
        <SelectValue placeholder={msg("devices.tools_unknown")} />
      </SelectTrigger>
      <SelectContent>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function DeviceSettingRows({ ios, detail, busy, act }: ToolProps & { ios: boolean; detail: DeviceDetail }) {
  const { settings } = detail;
  const [turned, setTurned] = React.useState<DeviceOrientation | undefined>(undefined);
  return (
    <>
      <Row label={msg("devices.appearance")}>
        <Segmented
          size="sm"
          label={msg("devices.appearance")}
          value={settings.appearance ?? ""}
          onChange={(value) => void act({ type: "setAppearance", value: value as "light" | "dark" })}
          options={(["light", "dark"] as const).map((value) => ({
            value,
            label: msg(`devices.appearance_${value}`),
            disabled: busy || settings.appearance === undefined,
          }))}
        />
      </Row>
      <Row label={msg("devices.text_size")}>
        <Choice
          label={msg("devices.text_size")}
          value={settings.textSize}
          disabled={busy || settings.textSize === undefined}
          options={TEXT_SIZES.map((value) => ({ value, label: textSizeName(value) }))}
          onChange={(value) => void act({ type: "setTextSize", value })}
        />
      </Row>
      {ios ? (
        <>
          <Row label={msg("devices.liquid_glass")}>
            <Choice
              label={msg("devices.liquid_glass")}
              value={settings.liquidGlass}
              disabled={busy || settings.liquidGlass === undefined}
              options={(["clear", "tinted"] as const).map((value) => ({
                value,
                label: msg(`devices.liquid_glass_${value}`),
              }))}
              onChange={(value) => void act({ type: "setLiquidGlass", value })}
            />
          </Row>
          <Row label={msg("devices.color_filter")}>
            <Choice
              label={msg("devices.color_filter")}
              value={settings.colorFilter}
              disabled={busy || settings.colorFilter === undefined}
              options={COLOR_FILTERS.map((value) => ({
                value,
                label: msg(`devices.color_filter_${value.replace("-", "_") as "red_green"}`),
              }))}
              onChange={(value) => void act({ type: "setColorFilter", value })}
            />
          </Row>
        </>
      ) : (
        <Row label={msg("devices.orientation")}>
          <Choice
            label={msg("devices.orientation")}
            value={turned}
            disabled={busy}
            options={ORIENTATIONS.map((value) => ({ value, label: msg(`devices.orientation_${value}`) }))}
            onChange={async (value) => {
              if (await act({ type: "setOrientation", value })) setTurned(value);
            }}
          />
        </Row>
      )}
      {(ios ? IOS_TOGGLES : ANDROID_TOGGLES).map((setting) => (
        <Row key={setting} label={msg(`devices.toggle_${setting}`)}>
          <Switch
            aria-label={msg(`devices.toggle_${setting}`)}
            checked={settings[setting] ?? false}
            disabled={busy || settings[setting] === undefined}
            onCheckedChange={(value) => void act({ type: "setToggle", setting, value })}
          />
        </Row>
      ))}
      {ios && (
        <Button variant="outline" size="sm" disabled={busy} onClick={() => void act({ type: "shake" })}>
          {msg("devices.shake")}
        </Button>
      )}
    </>
  );
}

export function textSizeName(value: (typeof TEXT_SIZES)[number]): string {
  return msg(`devices.text_size_${value.replace("-", "_") as "extra_large"}`);
}

export { TEXT_SIZES };

/** A text and its button on one line. Enter does the same as the button. */
function Send({
  label,
  placeholder,
  submit,
  disabled,
  valid,
  onSend,
}: {
  label: string;
  placeholder: string;
  submit: string;
  disabled: boolean;
  valid: (text: string) => boolean;
  onSend: (text: string) => void;
}) {
  const [text, setText] = React.useState("");
  const ready = !disabled && valid(text.trim());
  return (
    <form
      className="flex items-center gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready) onSend(text.trim());
      }}
    >
      <Input
        dir="ltr"
        value={text}
        aria-label={label}
        placeholder={placeholder}
        onChange={(event) => setText(event.target.value)}
        className="h-8 min-w-0 flex-1 text-[13px]"
      />
      <Button type="submit" variant="outline" size="sm" disabled={!ready}>
        {submit}
      </Button>
    </form>
  );
}

function AppTools({ front, busy, act }: ToolProps & { front: string | null }) {
  return (
    <>
      <div className="flex min-w-0 flex-col">
        <span className="text-xs text-muted-foreground">{msg("devices.app_front")}</span>
        <bdi className="truncate font-mono text-[13px]" title={front ?? undefined}>
          {front ?? msg("devices.app_none")}
        </bdi>
      </div>
      {front !== null && (
        <div className="grid grid-cols-2 gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={async () => {
              if (await act({ type: "terminateApp", appId: front }))
                void act({ type: "launchApp", appId: front });
            }}
          >
            {msg("devices.app_restart")}
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => void act({ type: "terminateApp", appId: front })}
          >
            {msg("devices.app_stop")}
          </Button>
        </div>
      )}
      <Send
        label={msg("devices.app_id")}
        placeholder="com.example.app"
        submit={msg("devices.app_launch")}
        disabled={busy}
        valid={(text) => /^[\w.-]+$/.test(text)}
        onSend={(appId) => void act({ type: "launchApp", appId })}
      />
      <Send
        label={msg("devices.app_url")}
        placeholder="https://example.com"
        submit={msg("devices.app_open_url")}
        disabled={busy}
        valid={(text) => URL_SHAPE.test(text)}
        onSend={(url) => void act({ type: "openUrl", url })}
      />
    </>
  );
}

function PlaceTools({ ios, busy, act }: ToolProps & { ios: boolean }) {
  const [latitude, setLatitude] = React.useState("");
  const [longitude, setLongitude] = React.useState("");
  const at = { latitude: numberIn(latitude, 90), longitude: numberIn(longitude, 180) };
  const go = (place: { latitude: number; longitude: number }) => void act({ type: "setLocation", ...place });
  return (
    <>
      <div className="flex flex-wrap gap-2">
        {PLACES.map(({ id, ...place }) => (
          <Button
            key={id}
            variant="outline"
            size="xs"
            disabled={busy}
            onClick={() => {
              setLatitude(String(place.latitude));
              setLongitude(String(place.longitude));
              go(place);
            }}
          >
            {msg(`devices.place_${id}`)}
          </Button>
        ))}
      </div>
      <div className="grid grid-cols-2 gap-2">
        <Input
          dir="ltr"
          inputMode="decimal"
          value={latitude}
          aria-label={msg("devices.latitude")}
          placeholder={msg("devices.latitude")}
          onChange={(event) => setLatitude(event.target.value)}
          className="h-8 text-[13px]"
        />
        <Input
          dir="ltr"
          inputMode="decimal"
          value={longitude}
          aria-label={msg("devices.longitude")}
          placeholder={msg("devices.longitude")}
          onChange={(event) => setLongitude(event.target.value)}
          className="h-8 text-[13px]"
        />
      </div>
      <div className="flex gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={busy || at.latitude === null || at.longitude === null}
          onClick={() => {
            if (at.latitude !== null && at.longitude !== null)
              go({ latitude: at.latitude, longitude: at.longitude });
          }}
        >
          {msg("devices.place_set")}
        </Button>
        {ios && (
          <Button variant="ghost" size="sm" disabled={busy} onClick={() => void act({ type: "clearLocation" })}>
            {msg("devices.place_clear")}
          </Button>
        )}
      </div>
    </>
  );
}

function PermissionTools({ ios, front, busy, act }: ToolProps & { ios: boolean; front: string | null }) {
  const [typed, setTyped] = React.useState<string | null>(null);
  const [permission, setPermission] = React.useState<DevicePermission>("camera");
  const appId = (typed ?? front ?? "").trim();
  const decide = (decision: "grant" | "revoke" | "reset") =>
    void act({ type: "setPermission", appId, permission, decision });
  return (
    <>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="device-permission-app" className="text-xs text-muted-foreground">
          {msg("devices.app_id")}
        </Label>
        <Input
          id="device-permission-app"
          dir="ltr"
          value={typed ?? front ?? ""}
          placeholder="com.example.app"
          onChange={(event) => setTyped(event.target.value)}
          className="h-8 text-[13px]"
        />
      </div>
      <Row label={msg("devices.permission")}>
        <Choice
          label={msg("devices.permission")}
          value={permission}
          disabled={busy}
          options={PERMISSIONS[ios ? "ios" : "android"].map((value) => ({
            value,
            label: msg(`devices.permission_${value.replace("-", "_") as "media_library"}`),
          }))}
          onChange={setPermission}
        />
      </Row>
      <div className="flex gap-2">
        {(ios ? (["grant", "revoke", "reset"] as const) : (["grant", "revoke"] as const)).map((decision) => (
          <Button
            key={decision}
            variant="outline"
            size="sm"
            disabled={busy || appId === ""}
            onClick={() => decide(decision)}
          >
            {msg(`devices.permission_${decision}`)}
          </Button>
        ))}
      </div>
    </>
  );
}

function isObject(text: string): boolean {
  try {
    const value: unknown = JSON.parse(text);
    return typeof value === "object" && value !== null && !Array.isArray(value);
  } catch {
    return false;
  }
}

function PushTools({ front, busy, act }: ToolProps & { front: string | null }) {
  const [payload, setPayload] = React.useState(() =>
    JSON.stringify({ aps: { alert: { title: "Skynet", body: msg("devices.push_sample") } } }, null, 2),
  );
  return (
    <>
      <Textarea
        dir="ltr"
        rows={6}
        value={payload}
        aria-label={msg("devices.push_payload")}
        aria-invalid={!isObject(payload) || undefined}
        onChange={(event) => setPayload(event.target.value)}
        className="font-mono text-xs"
      />
      {front === null && <p className="text-xs text-muted-foreground">{msg("devices.push_needs_app")}</p>}
      <Button
        variant="outline"
        size="sm"
        className="self-start"
        disabled={busy || front === null || !isObject(payload)}
        onClick={() => {
          if (front !== null) void act({ type: "sendPush", appId: front, payload });
        }}
      >
        {msg("devices.push_send")}
      </Button>
    </>
  );
}

function Log({ entries }: { entries: ReturnType<typeof useDeviceLog>["entries"] }) {
  if (entries.length === 0) return <p className="text-xs text-muted-foreground">{msg("devices.log_empty")}</p>;
  return (
    <ol dir="ltr" className="max-h-60 overflow-y-auto font-mono text-xs leading-5">
      {entries.toReversed().map(({ id, time, text }) => (
        <li key={id} className="flex gap-2">
          <time className="shrink-0 text-muted-foreground">{time.slice(11, 19)}</time>
          <span className="min-w-0 break-words">{text}</span>
        </li>
      ))}
    </ol>
  );
}
