import { loadPreview } from "../load-texts";
import { AppUpdatePreview } from "./app-update-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts, now } = await loadPreview("app-update");
  return <AppUpdatePreview texts={texts} now={now} />;
}
