"use client";

import * as React from "react";
import { toast } from "react-toastify";
import {
  ApiError,
  getCliSettings,
  updateCliSettings,
  type CliSettings,
  type CliSettingsChange,
  type CliSettingsField,
} from "@/shared/lib/api";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { msg } from "@/shared/lib/messages";
import { isPairedBrowser } from "@/shared/lib/runtime-env";
import { userErrorMessage } from "@/shared/lib/user-error";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import { syncEngineAccounts } from "../lib/engine-accounts";

/** Why the backend refused a change, with the variable, flag or field it is about. */
export interface SettingsFailure {
  text: string;
  name: string | null;
}

export type SaveSettings = (
  change: CliSettingsChange,
  field?: CliSettingsField,
) => Promise<SettingsFailure | null>;

function settingsFailure(error: unknown, field?: CliSettingsField): SettingsFailure {
  const code = error instanceof ApiError ? error.code : undefined;
  const name = error instanceof ApiError ? String(error.params?.name ?? "") : "";
  const number = (value: number | null | undefined) =>
    (value ?? 0).toLocaleString(getActiveIntlLocale());
  switch (code) {
    case "env_name":
    case "env_credential":
    case "env_value":
    case "env_reference":
    case "env_count":
    case "program":
    case "folder":
    case "flags":
    case "url":
      return { text: msg(`cli_settings.error.${code}`), name };
    case "env_reserved":
    case "flag_blocked":
    case "file":
      return { text: msg(`cli_settings.error.${code}`, { name }), name };
    case "number":
      return {
        text: msg("cli_settings.error.number", { min: number(field?.min), max: number(field?.max) }),
        name,
      };
    case "choice":
    case "value":
    case "field":
      return { text: msg("cli_settings.error.value"), name };
    default:
      return { text: userErrorMessage(error, msg("local_providers.wizard.save_failed")), name: null };
  }
}

/** The settings of one CLI, and the call that changes them. Mount it again for another CLI. */
export function useCliSettings(id: string): {
  settings: CliSettings | null;
  failed: boolean;
  reload: () => void;
  save: SaveSettings;
} {
  const [settings, setSettings] = React.useState<CliSettings | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [tries, setTries] = React.useState(0);
  React.useEffect(() => {
    let active = true;
    getCliSettings(id).then(
      (next) => {
        if (!active) return;
        setSettings(next);
        setFailed(false);
      },
      () => active && setFailed(true),
    );
    return () => {
      active = false;
    };
  }, [id, tries]);
  // Two requests can arrive in the wrong order, so each change waits for the one before it.
  const last = React.useRef<Promise<unknown>>(Promise.resolve());
  const save = React.useCallback<SaveSettings>(
    async (change, field) => {
      const request = last.current.then(() => updateCliSettings(id, change));
      last.current = request.catch(() => {});
      try {
        setSettings(await request);
        // For a paired browser the backend does this itself.
        if (!isPairedBrowser()) await syncEngineAccounts();
      } catch (error) {
        return settingsFailure(error, field);
      }
      toast.success(msg("settings.saved"), { autoClose: 1500, toastId: "settings-saved" });
      // Another program can be a CLI that was missing, and each setting can change its models.
      window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
      return null;
    },
    [id],
  );
  return { settings, failed, reload: () => setTries((n) => n + 1), save };
}
