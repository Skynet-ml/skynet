import type { MessageKey } from "@/shared/lib/messages";

/** The text of each reason that a sign-in ends with. */
export const LOGIN_ERROR_KEYS: Record<string, MessageKey> = {
  not_available: "local_providers.login.error.not_available",
  env_secret: "local_providers.login.error.env_secret",
  not_installed: "local_providers.login.error.not_installed",
  start_failed: "local_providers.login.error.start_failed",
  timed_out: "local_providers.login.error.timed_out",
  sign_in_failed: "local_providers.login.error.sign_in_failed",
  cancelled: "local_providers.login.error.cancelled",
  command_failed: "local_providers.login.error.command_failed",
};
