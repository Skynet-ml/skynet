import { loadPreview } from "../load-texts";
import { SettingsRowsPreview } from "./settings-rows-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts } = await loadPreview(
    "text-generation",
    "keep-awake",
    "background-service",
    "desktop-behaviour",
    "accessibility",
    "telemetry",
    "broadcast-mode",
    "managed-policy",
    "custom-frontends",
    "organise-chats-settings",
  );
  return <SettingsRowsPreview texts={texts} />;
}
