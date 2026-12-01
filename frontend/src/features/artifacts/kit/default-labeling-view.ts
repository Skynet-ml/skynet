/**
 * The default labeling UI (SKY-1054), as one `component_view` on the kit:
 * a filter, the progress, one row at a time and its label controls, with
 * the AI help and the judge when a model is given. The agent can write this
 * description as is, or change it.
 */

import type { LabelControl } from "./schema";

export interface DefaultLabelingOptions {
  /** The label choices of the main column. */
  labels: string[];
  /** The main label column. */
  column?: string;
  /** Also write a free-text reason and a 0 to 1 confidence next to the label. */
  reasonColumn?: string;
  confidenceColumn?: string;
  /** The model for the AI help and the judge; without one, the view has neither. */
  model?: string;
}

/**
 * Build the default labeling view.
 *
 * Args:
 *   options: The labels, the columns to write and the model.
 *
 * Returns:
 *   The view description, ready for `JSON.stringify` and `parseComponentView`.
 */
export function defaultLabelingView(options: DefaultLabelingOptions): Record<string, unknown> {
  const column = options.column ?? "label";
  const controls: LabelControl[] = [{ column, control: "single", options: options.labels }];
  if (options.reasonColumn) controls.push({ column: options.reasonColumn, control: "text" });
  if (options.confidenceColumn) {
    controls.push({ column: options.confidenceColumn, control: "number", min: 0, max: 1 });
  }
  const children: Array<Record<string, unknown>> = [
    { type: "filter_bar" },
    { type: "progress" },
    { type: "row_viewer" },
    { type: "label_controls", controls },
  ];
  if (options.model) {
    children.push({ type: "ai_help", model: options.model });
    children.push({ type: "judge", model: options.model });
  }
  return { version: 1, label_column: column, children };
}
