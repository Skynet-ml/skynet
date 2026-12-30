import { loadPreview } from "../load-texts";
import { DevicesPreview } from "./devices-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts } = await loadPreview("devices");
  return <DevicesPreview texts={texts} />;
}
