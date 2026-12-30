import { loadPreview } from "../load-texts";
import { BroadcastModePreview } from "./broadcast-mode-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts } = await loadPreview("broadcast-mode");
  return <BroadcastModePreview texts={texts} />;
}
