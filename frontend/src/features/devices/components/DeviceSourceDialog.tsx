"use client";

import * as React from "react";

import { engineCall, EngineError } from "@/features/local-engine";
import { isReference, SecretPlace } from "@/features/local-engine/secret-place";
import type { DeviceSource, DeviceSourceInput, SecretReference } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { FieldMessage, useFieldError } from "@/shared/ui/field-error";
import { NumberInput } from "@/shared/ui/number-input";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";

/** The numbers of a source, with the limits that the engine checks. */
const LIMITS = {
  expo: { maxDevices: [1, 20], maxMinutes: [1, 115], idleMinutes: [1, 60] },
  simlock: { maxDevices: [1, 20], maxMinutes: [5, 240] },
} as const;

type Field = "name" | "address" | "port" | "keyFile" | "token" | "maxDevices" | "maxMinutes" | "idleMinutes";
const NO_APP = "none";

interface Computer {
  thisComputer: boolean;
  platforms: ReadonlyArray<"ios" | "android">;
}

interface Account {
  signedInAs: string;
  apps: ReadonlyArray<{ id: string; name: string }>;
}

/** Adds or changes one place with devices: a machine over SSH, the simulators of Expo, or a Simlock gateway. */
export function DeviceSourceDialog({
  source,
  isNew,
  onClose,
  onSaved,
}: {
  source: DeviceSource;
  isNew: boolean;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { kind } = source;
  const [name, setName] = React.useState(source.name);
  const [address, setAddress] = React.useState(source.kind === "expo" ? "" : source.address);
  const [port, setPort] = React.useState<number | null>(source.kind === "ssh" ? (source.port ?? null) : null);
  const [keyFile, setKeyFile] = React.useState(source.kind === "ssh" ? (source.keyFile ?? "") : "");
  const [token, setToken] = React.useState("");
  const [place, setPlace] = React.useState<SecretReference | null>(null);
  const secret = place ?? token.trim();
  const [appId, setAppId] = React.useState(source.kind === "expo" ? (source.appId ?? NO_APP) : NO_APP);
  const [maxDevices, setMaxDevices] = React.useState(source.kind === "ssh" ? 1 : source.maxDevices);
  const [maxMinutes, setMaxMinutes] = React.useState(source.kind === "ssh" ? 1 : source.maxMinutes);
  const [idleMinutes, setIdleMinutes] = React.useState(source.kind === "expo" ? source.idleMinutes : 1);
  const [account, setAccount] = React.useState<Account | null>(null);
  const [computer, setComputer] = React.useState<Computer | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [wrong, setWrong] = React.useState<Field | null>(null);
  const error = useFieldError();
  const form = React.useId();
  const id = (field: Field) => `${form}-${field}`;
  const field = (own: Field) => (wrong === own ? error.field : {});
  const change = (own: Field) => {
    if (wrong === own || wrong === null) {
      setWrong(null);
      error.clear();
    }
    if (own === "token" || own === "address") setAccount(null);
    if (own === "address" || own === "port" || own === "keyFile") setComputer(null);
  };

  const refuse = (own: Field | null, text: string) => {
    setWrong(own);
    error.report(text);
  };
  const failed = (reason: unknown) => {
    const field = reason instanceof EngineError && reason.code === "invalid" ? reason.reason : undefined;
    const known = (["name", "address", "port", "keyFile", "token", "maxDevices", "maxMinutes", "idleMinutes"] as const).find(
      (item) => item === field,
    );
    refuse(known ?? null, known ? msg(`devices.source_wrong_${known}`) : msg("devices.action_failed"));
  };

  const check = async () => {
    setBusy(true);
    change("token");
    try {
      setAccount(
        await engineCall<Account>("deviceHosts", "check", {
          kind: kind as "expo" | "simlock",
          token: secret,
          ...(kind === "simlock" ? { address: address.trim() } : {}),
        }),
      );
    } catch (reason) {
      if (reason instanceof EngineError && reason.code === "refused") refuse("token", msg("devices.source_wrong_token"));
      else failed(reason);
    } finally {
      setBusy(false);
    }
  };

  const input = (): DeviceSourceInput => {
    const own = { id: source.id, name: name.trim() };
    const login = secret ? { token: secret } : {};
    switch (kind) {
      case "ssh":
        return {
          ...own,
          kind,
          address: address.trim(),
          ...(port === null ? {} : { port }),
          ...(keyFile.trim() ? { keyFile: keyFile.trim() } : {}),
        };
      case "expo":
        return { ...own, ...login, kind, maxDevices, maxMinutes, idleMinutes, ...(appId === NO_APP ? {} : { appId }) };
      case "simlock":
        return { ...own, ...login, kind, address: address.trim(), maxDevices, maxMinutes };
    }
  };

  const testComputer = async () => {
    setComputer(null);
    setWrong(null);
    error.clear();
    setBusy(true);
    try {
      // The name is not part of the connection, so a test does not wait for it.
      const own = input();
      setComputer(await engineCall<Computer>("deviceHosts", "testComputer", { ...own, name: own.name || own.id }));
    } catch (reason) {
      if (reason instanceof EngineError && reason.code === "invalid") failed(reason);
      else refuse("address", msg("devices.source_unreachable"));
    } finally {
      setBusy(false);
    }
  };
  const found = (result: Computer) => {
    if (result.thisComputer) return msg("devices.source_is_this_computer");
    if (result.platforms.length === 0) return msg("devices.source_connected_empty");
    return msg("devices.source_connected", {
      platforms: result.platforms.map((item) => msg(`devices.platform_${item}`)).join(", "),
    });
  };

  const save = async () => {
    if (!name.trim()) return refuse("name", msg("devices.source_wrong_name"));
    if (kind !== "expo" && !address.trim()) return refuse("address", msg("devices.source_wrong_address"));
    if (kind !== "ssh" && (place ? !isReference(place) : isNew && !secret)) return refuse("token", msg("devices.source_wrong_token"));
    if (kind === "expo" && idleMinutes >= maxMinutes)
      return refuse("idleMinutes", msg("devices.source_wrong_idleMinutes"));
    setBusy(true);
    try {
      await engineCall<void>("deviceHosts", "save", input());
      onSaved();
    } catch (reason) {
      failed(reason);
    } finally {
      setBusy(false);
    }
  };

  const text = (own: Field, value: string, set: (value: string) => void, placeholder?: string, type = "text") => {
    const input = (
      <Input
        id={id(own)}
        type={type}
        value={value}
        placeholder={placeholder}
        dir={own === "name" ? "auto" : "ltr"}
        autoComplete="off"
        spellCheck={false}
        {...field(own)}
        onChange={(event) => {
          set(event.target.value);
          change(own);
        }}
      />
    );
    return (
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={id(own)}>{msg(`devices.source_${own === "address" ? `address_${kind as "ssh"}` : own}` as "devices.source_name")}</Label>
        {own === "token" ? (
          <SecretPlace
            value={place}
            onChange={(next) => {
              setPlace(next);
              change("token");
            }}
            disabled={busy}
          >
            {input}
          </SecretPlace>
        ) : (
          input
        )}
        {wrong === own && <FieldMessage id={error.messageId} message={error.message} />}
      </div>
    );
  };
  const number = (own: "maxDevices" | "maxMinutes" | "idleMinutes", value: number, set: (value: number) => void) => {
    const limits: Partial<Record<string, readonly [number, number]>> = kind === "ssh" ? {} : LIMITS[kind];
    const [min, max] = limits[own] ?? [1, 1];
    return (
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={id(own)}>{msg(`devices.source_${own}`)}</Label>
        <NumberInput
          id={id(own)}
          value={value}
          min={min}
          max={max}
          step={1}
          onChange={(next) => {
            set(next);
            change(own);
          }}
        />
        {wrong === own && <FieldMessage id={error.messageId} message={error.message} />}
      </div>
    );
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent>
        <DialogTitleRow title={msg(`devices.source_kind_${kind}`)} description={msg(`devices.source_hint_${kind}`)} />
        <form
          id={form}
          className="flex flex-col gap-4"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          {text("name", name, setName)}
          {kind === "ssh" && (
            <>
              {text("address", address, setAddress, "user@mac.example.com")}
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={id("port")}>{msg("devices.source_port")}</Label>
                <NumberInput
                  id={id("port")}
                  value={port ?? ""}
                  min={1}
                  max={65535}
                  step={1}
                  placeholder={22}
                  onChange={(next) => {
                    setPort(next);
                    change("port");
                  }}
                  onClear={() => setPort(null)}
                />
                {wrong === "port" && <FieldMessage id={error.messageId} message={error.message} />}
              </div>
              {text("keyFile", keyFile, setKeyFile, "~/.ssh/id_ed25519")}
              <div className="flex min-h-8 flex-wrap items-center gap-3">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy || !address.trim()}
                  onClick={() => void testComputer()}
                >
                  {msg("devices.source_check")}
                </Button>
                {computer && (
                  <span role="status" className="text-xs text-muted-foreground">
                    {found(computer)}
                  </span>
                )}
              </div>
            </>
          )}
          {kind === "simlock" && text("address", address, setAddress, "https://simlock.example.com")}
          {kind !== "ssh" && (
            <>
              {text("token", token, setToken, isNew ? undefined : msg("devices.source_token_kept"), "password")}
              <div className="flex min-h-8 flex-wrap items-center gap-3">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy || !(place ? isReference(place) : secret) || (kind === "simlock" && !address.trim())}
                  onClick={() => void check()}
                >
                  {msg("devices.source_check")}
                </Button>
                {account && (
                  <span role="status" className="text-xs text-muted-foreground">
                    {msg("devices.source_signed_in", { name: account.signedInAs })}
                  </span>
                )}
              </div>
              {kind === "expo" && (account !== null || appId !== NO_APP) && (
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor={`${form}-app`}>{msg("devices.source_app")}</Label>
                  <Select value={appId} onValueChange={setAppId}>
                    <SelectTrigger id={`${form}-app`} className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={NO_APP}>{msg("devices.source_app_none")}</SelectItem>
                      {(account?.apps ?? [{ id: appId, name: appId }])
                        .filter((app) => app.id !== NO_APP)
                        .map((app) => (
                          <SelectItem key={app.id} value={app.id}>
                            <bdi>{app.name}</bdi>
                          </SelectItem>
                        ))}
                    </SelectContent>
                  </Select>
                </div>
              )}
              <div className="grid gap-4 sm:grid-cols-2">
                {number("maxDevices", maxDevices, setMaxDevices)}
                {number("maxMinutes", maxMinutes, setMaxMinutes)}
                {kind === "expo" && number("idleMinutes", idleMinutes, setIdleMinutes)}
              </div>
            </>
          )}
          {wrong === null && <FieldMessage id={error.messageId} message={error.message} />}
        </form>
        <DialogFooter>
          <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
            {msg("settings.keys.cancel")}
          </Button>
          <Button type="submit" form={form} disabled={busy}>
            {msg("devices.source_save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
