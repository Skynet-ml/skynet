import { loadPreview } from "../load-texts";
import { ReviewGuidesPreview } from "./review-guides-preview";

export default async function Page() {
  return <ReviewGuidesPreview {...await loadPreview("review-guides")} />;
}
