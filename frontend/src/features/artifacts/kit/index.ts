/** The artifact component kit (SKY-1054): the `component_view` host, its schema and the default labeling view. */

export { ComponentView, type KitState } from "./ComponentView";
export { defaultLabelingView, type DefaultLabelingOptions } from "./default-labeling-view";
export { parseComponentView, type ComponentViewSpec, type ViewError } from "./schema";
export { ARTIFACT_DATA_EVENT } from "./use-dataset-rows";
