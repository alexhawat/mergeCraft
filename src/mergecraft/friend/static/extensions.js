/**
 * Append-only extension points. A later plan adds one entry to an array here
 * instead of editing `pages/pipeline.js`, which keeps that page a merge
 * hotspot of one line per feature.
 *
 * `toolbar` entries: `{id, label, onClick(context)}` or `{id, label, href(context)}`.
 * `inspectorSections` entries: `{id, render(container, context)}`.
 * `stagePanels` entries: `{stage, load(context)}`.
 */

export const toolbar = [];

export const inspectorSections = [];

export const stagePanels = [];
