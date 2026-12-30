import { loadPreview } from "../load-texts";
import { HomeWidgetsPreview } from "./home-widgets-preview";

// Sample data only. The product never links here, and the whole folder goes away at the join.
export default async function Page() {
  const { texts, now } = await loadPreview("home-widgets");
  return <HomeWidgetsPreview texts={texts} now={now} />;
}
