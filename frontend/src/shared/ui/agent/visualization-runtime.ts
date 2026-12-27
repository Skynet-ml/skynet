/**
 * The chart library that a visualization frame runs, as script text: d3,
 * then Observable Plot's browser build, which reads the global `d3`. The
 * frame has no network, so the scripts go into its document inline. The
 * renderer imports this module only when a reply holds a visualization.
 */

// Relative paths: the packages' `exports` fields do not list their browser builds.
import d3 from "../../../../node_modules/d3/dist/d3.min.js?raw";
import plot from "../../../../node_modules/@observablehq/plot/dist/plot.umd.min.js?raw";

export const VISUALIZATION_RUNTIME = [d3, plot];
