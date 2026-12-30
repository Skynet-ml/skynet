import { loadPreview } from "../load-texts";
import { MachineHandoffPreview } from "./machine-handoff-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts } = await loadPreview("machine-handoff");
  return <MachineHandoffPreview texts={texts} />;
}
